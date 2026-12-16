// SPDX-License-Identifier: MIT
/*
 * MQTT connection and Home Assistant discovery.
 *
 * Topics below the configured base topic:
 *   status                          online / offline (availability, retained)
 *   fan_speed, fan_rpm, fan_running, reason, ip          every device
 *   target_speed, ventilating, inside_temp, inside_rh, inside_dp,
 *   outside_temp, outside_rh, outside_dp, dp_diff, crew_online   captain
 *   mode, manual_speed, target_rh, boost   state, with <key>/set to change (captain)
 *   restart/set                     button (payload PRESS)
 *
 * The client also subscribes to the topics configured as MQTT climate
 * sources and hands their values to the climate module.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_mac.h"
#include "esp_app_desc.h"
#include "esp_system.h"
#include "mqtt_client.h"
#include "cJSON.h"
#include "settings.h"
#include "wifi.h"
#include "fan.h"
#include "climate.h"
#include "control.h"
#include "crew.h"
#include "mqtt_ha.h"

#define POLL_INTERVAL_MS 500

static const char *TAG = "mqtt";

typedef struct {
    const char *component, *key, *name, *unit, *device_class, *icon;
    bool captain_only, diagnostic;
    int  min_interval_s;        /* rate limit for noisy values */
} entity_t;

enum {
    E_FAN_SPEED, E_FAN_RPM, E_FAN_RUNNING, E_REASON, E_IP,
    E_TARGET, E_VENTILATING, E_T_IN, E_RH_IN, E_DP_IN, E_T_OUT, E_RH_OUT, E_DP_OUT,
    E_DP_DIFF, E_CREW_ONLINE, E_MODE, E_MANUAL, E_TARGET_RH, E_BOOST, E_RESTART,
    E_COUNT
};

static const entity_t k_entities[E_COUNT] = {
    [E_FAN_SPEED]   = { "sensor", "fan_speed", "Fan speed", "%", NULL, "mdi:fan" },
    [E_FAN_RPM]     = { "sensor", "fan_rpm", "Fan RPM", "rpm", NULL, "mdi:speedometer", .min_interval_s = 10 },
    [E_FAN_RUNNING] = { "binary_sensor", "fan_running", "Fan running", NULL, "running", NULL },
    [E_REASON]      = { "sensor", "reason", "State", NULL, NULL, "mdi:information-outline" },
    [E_IP]          = { "sensor", "ip", "IP address", NULL, NULL, "mdi:ip-network", .diagnostic = true },
    [E_TARGET]      = { "sensor", "target_speed", "Ventilation speed", "%", NULL, "mdi:fan", true },
    [E_VENTILATING] = { "binary_sensor", "ventilating", "Ventilating", NULL, "running", NULL, true },
    [E_T_IN]        = { "sensor", "inside_temp", "Inside temperature", "°C", "temperature", NULL, true },
    [E_RH_IN]       = { "sensor", "inside_rh", "Inside humidity", "%", "humidity", NULL, true },
    [E_DP_IN]       = { "sensor", "inside_dp", "Inside dew point", "°C", "temperature", "mdi:water-thermometer", true },
    [E_T_OUT]       = { "sensor", "outside_temp", "Outside temperature", "°C", "temperature", NULL, true },
    [E_RH_OUT]      = { "sensor", "outside_rh", "Outside humidity", "%", "humidity", NULL, true },
    [E_DP_OUT]      = { "sensor", "outside_dp", "Outside dew point", "°C", "temperature", "mdi:water-thermometer", true },
    [E_DP_DIFF]     = { "sensor", "dp_diff", "Dew point difference", "K", NULL, "mdi:delta", true },
    [E_CREW_ONLINE] = { "sensor", "crew_online", "Crew online", NULL, NULL, "mdi:account-group", true, true },
    [E_MODE]        = { "select", "mode", "Mode", NULL, NULL, "mdi:fan-auto", true },
    [E_MANUAL]      = { "number", "manual_speed", "Manual speed", "%", NULL, "mdi:fan-speed-2", true },
    [E_TARGET_RH]   = { "number", "target_rh", "Target humidity", "%", NULL, "mdi:water-percent", true },
    [E_BOOST]       = { "switch", "boost", "Boost", NULL, NULL, "mdi:rocket-launch", true },
    [E_RESTART]     = { "button", "restart", "Restart", NULL, "restart", NULL, .diagnostic = true },
};

/* Everything the client is configured with; a change means reconnect */
typedef struct {
    mqtt_settings_t mqtt;
    int  role;
    char name[32];
    char climate_topic[2][2][96];       /* [side][kind], "" = not used */
} client_cfg_t;

static char s_device_id[32];
static esp_mqtt_client_handle_t s_client;
static client_cfg_t s_cfg;
static char s_set_prefix[48];

static volatile bool s_connected, s_republish, s_restart_req;
static char s_error[64];

static struct {
    char last[40];
    int64_t at_s;
} s_cache[E_COUNT];

static int64_t now_s(void) { return esp_timer_get_time() / 1000000; }

void mqtt_ha_get_status(bool *enabled, bool *connected, char *error, size_t errlen)
{
    *enabled = s_cfg.mqtt.enabled;
    *connected = s_connected;
    strlcpy(error, s_cfg.mqtt.enabled && !s_connected ? s_error : "", errlen);
}

/* ------------------------------------------------------------------------ */
/* Publishing (MQTT task only)                                              */
/* ------------------------------------------------------------------------ */

static void pub_state(int e, const char *value, bool force)
{
    const entity_t *ent = &k_entities[e];
    if (!force) {
        if (!strcmp(s_cache[e].last, value)) return;
        if (ent->min_interval_s && now_s() - s_cache[e].at_s < ent->min_interval_s) return;
    }
    char topic[96];
    snprintf(topic, sizeof(topic), "%s/%s", s_cfg.mqtt.base_topic, ent->key);
    esp_mqtt_client_publish(s_client, topic, value, 0, 0, true);
    strlcpy(s_cache[e].last, value, sizeof(s_cache[e].last));
    s_cache[e].at_s = now_s();
}

static void pub_float(int e, float v, bool force)
{
    char buf[16];
    if (isnan(v)) strlcpy(buf, "None", sizeof(buf));    /* HA: unknown */
    else snprintf(buf, sizeof(buf), "%.1f", (double)v);
    pub_state(e, buf, force);
}

static void pub_int(int e, int v, bool force)
{
    char buf[16];
    snprintf(buf, sizeof(buf), "%d", v);
    pub_state(e, buf, force);
}

static void publish_states(bool force)
{
    fan_status_t fan;
    fan_get(&fan);
    control_status_t ctl;
    control_get(&ctl);
    wifi_info_t net;
    wifi_get_info(&net);

    pub_int(E_FAN_SPEED, fan.speed, force);
    pub_int(E_FAN_RPM, fan.rpm / 10 * 10, force);
    pub_state(E_FAN_RUNNING, fan.running ? "ON" : "OFF", force);
    pub_state(E_REASON, k_reason_tokens[ctl.reason], force);
    if (net.ip[0]) pub_state(E_IP, net.ip, force);
    if (s_cfg.role != ROLE_CAPTAIN) return;

    climate_side_t in, out;
    climate_get(&in, &out);
    const settings_t *s = settings_lock();
    const int mode = s->ctl.mode, manual = s->ctl.manual_speed;
    const float target_rh = s->ctl.target_rh;
    settings_unlock();

    pub_int(E_TARGET, ctl.target, force);
    pub_state(E_VENTILATING, ctl.target > 0 ? "ON" : "OFF", force);
    pub_float(E_T_IN, in.valid ? in.t : NAN, force);
    pub_float(E_RH_IN, in.valid ? in.rh : NAN, force);
    pub_float(E_DP_IN, in.valid ? in.dp : NAN, force);
    pub_float(E_T_OUT, out.valid ? out.t : NAN, force);
    pub_float(E_RH_OUT, out.valid ? out.rh : NAN, force);
    pub_float(E_DP_OUT, out.valid ? out.dp : NAN, force);
    pub_float(E_DP_DIFF, ctl.dp_diff, force);
    pub_int(E_CREW_ONLINE, crew_online_count(), force);
    pub_state(E_MODE, k_mode_tokens[mode], force);
    pub_int(E_MANUAL, manual, force);
    pub_int(E_TARGET_RH, (int)lroundf(target_rh), force);
    pub_state(E_BOOST, ctl.boost_left_s > 0 ? "ON" : "OFF", force);
}

/* ------------------------------------------------------------------------ */
/* Home Assistant discovery                                                 */
/* ------------------------------------------------------------------------ */

static void discovery_topic(char *buf, size_t len, const client_cfg_t *cfg, const entity_t *ent)
{
    snprintf(buf, len, "%s/%s/%s/%s/config", cfg->mqtt.discovery_prefix, ent->component,
             s_device_id, ent->key);
}

static void publish_discovery(void)
{
    const esp_app_desc_t *app = esp_app_get_description();
    wifi_info_t net;
    wifi_get_info(&net);
    char buf[128], topic[128];

    for (int e = 0; e < E_COUNT; e++) {
        const entity_t *ent = &k_entities[e];
        discovery_topic(topic, sizeof(topic), &s_cfg, ent);
        if (ent->captain_only && s_cfg.role != ROLE_CAPTAIN) {
            esp_mqtt_client_publish(s_client, topic, "", 0, 1, true);
            continue;
        }
        const bool is_cmd = !strcmp(ent->component, "select") || !strcmp(ent->component, "number") ||
                            !strcmp(ent->component, "switch") || !strcmp(ent->component, "button");
        cJSON *o = cJSON_CreateObject();
        snprintf(buf, sizeof(buf), "%s_%s", s_device_id, ent->key);
        cJSON_AddStringToObject(o, "unique_id", buf);
        cJSON_AddStringToObject(o, "name", ent->name);
        snprintf(buf, sizeof(buf), "%s/status", s_cfg.mqtt.base_topic);
        cJSON_AddStringToObject(o, "availability_topic", buf);
        if (strcmp(ent->component, "button")) {
            snprintf(buf, sizeof(buf), "%s/%s", s_cfg.mqtt.base_topic, ent->key);
            cJSON_AddStringToObject(o, "state_topic", buf);
        }
        if (is_cmd) {
            snprintf(buf, sizeof(buf), "%s/%s/set", s_cfg.mqtt.base_topic, ent->key);
            cJSON_AddStringToObject(o, "command_topic", buf);
        }
        if (ent->unit) cJSON_AddStringToObject(o, "unit_of_measurement", ent->unit);
        if (ent->device_class) cJSON_AddStringToObject(o, "device_class", ent->device_class);
        if (ent->icon) cJSON_AddStringToObject(o, "icon", ent->icon);
        if (ent->diagnostic) cJSON_AddStringToObject(o, "entity_category", "diagnostic");
        if (!strcmp(ent->component, "sensor") && ent->unit) {
            cJSON_AddStringToObject(o, "state_class", "measurement");
        }
        if (e == E_MODE) {
            cJSON *opts = cJSON_AddArrayToObject(o, "options");
            for (int i = 0; i < 3; i++) cJSON_AddItemToArray(opts, cJSON_CreateString(k_mode_tokens[i]));
        } else if (e == E_MANUAL || e == E_TARGET_RH) {
            cJSON_AddNumberToObject(o, "min", e == E_MANUAL ? 0 : 20);
            cJSON_AddNumberToObject(o, "max", e == E_MANUAL ? 100 : 95);
            cJSON_AddNumberToObject(o, "step", 1);
            cJSON_AddStringToObject(o, "mode", "slider");
        } else if (e == E_RESTART) {
            cJSON_AddStringToObject(o, "payload_press", "PRESS");
        }

        cJSON *dev = cJSON_AddObjectToObject(o, "device");
        cJSON *ids = cJSON_AddArrayToObject(dev, "identifiers");
        cJSON_AddItemToArray(ids, cJSON_CreateString(s_device_id));
        cJSON_AddStringToObject(dev, "name", s_cfg.name);
        cJSON_AddStringToObject(dev, "manufacturer", "Vent Intent");
        cJSON_AddStringToObject(dev, "model", s_cfg.role == ROLE_CAPTAIN ? "Captain" : "Crew");
        cJSON_AddStringToObject(dev, "sw_version", app->version);
        if (net.ip[0]) {
            snprintf(buf, sizeof(buf), "http://%s/", net.ip);
            cJSON_AddStringToObject(dev, "configuration_url", buf);
        }

        char *json = cJSON_PrintUnformatted(o);
        cJSON_Delete(o);
        if (json) esp_mqtt_client_publish(s_client, topic, json, 0, 1, true);
        free(json);
    }
}

static void clear_discovery(const client_cfg_t *cfg)
{
    char topic[128];
    for (int e = 0; e < E_COUNT; e++) {
        discovery_topic(topic, sizeof(topic), cfg, &k_entities[e]);
        esp_mqtt_client_publish(s_client, topic, "", 0, 1, true);
    }
}

/* ------------------------------------------------------------------------ */
/* Commands and events                                                      */
/* ------------------------------------------------------------------------ */

static void handle_command(const char *key, const char *value)
{
    if (!strcmp(key, "restart")) {
        s_restart_req = true;
        return;
    }
    if (s_cfg.role != ROLE_CAPTAIN) return;
    if (!strcmp(key, "mode")) {
        for (int i = 0; i < 3; i++) {
            if (!strcasecmp(value, k_mode_tokens[i])) settings_set_mode(i);
        }
    } else if (!strcmp(key, "manual_speed")) {
        settings_set_manual_speed((int)lroundf(strtof(value, NULL)));
    } else if (!strcmp(key, "target_rh")) {
        settings_set_target_rh(strtof(value, NULL));
    } else if (!strcmp(key, "boost")) {
        control_boost(!strcasecmp(value, "ON"));
    }
}

static void handle_message(const char *topic, const char *value)
{
    /* Climate source? (may share a topic with nothing else) */
    for (int side = 0; side < 2; side++) {
        for (int kind = 0; kind < 2; kind++) {
            if (s_cfg.climate_topic[side][kind][0] && !strcmp(topic, s_cfg.climate_topic[side][kind])) {
                char *end;
                const float v = strtof(value, &end);
                if (end != value) climate_set(side, kind, v);
            }
        }
    }
    const size_t plen = strlen(s_set_prefix), tlen = strlen(topic);
    if (tlen > plen + 4 && !strncmp(topic, s_set_prefix, plen) && !strcmp(topic + tlen - 4, "/set")) {
        char key[32];
        const size_t klen = tlen - plen - 4;
        if (klen >= sizeof(key)) return;
        memcpy(key, topic + plen, klen);
        key[klen] = '\0';
        handle_command(key, value);
    }
}

static void on_mqtt_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    esp_mqtt_event_handle_t ev = data;

    switch ((esp_mqtt_event_id_t)id) {
    case MQTT_EVENT_CONNECTED: {
        ESP_LOGI(TAG, "Connected to broker");
        char topic[64];
        snprintf(topic, sizeof(topic), "%s/+/set", s_cfg.mqtt.base_topic);
        esp_mqtt_client_subscribe(s_client, topic, 0);
        for (int i = 0; i < 4; i++) {
            const char *t = s_cfg.climate_topic[i / 2][i % 2];
            if (t[0]) esp_mqtt_client_subscribe(s_client, t, 0);
        }
        s_error[0] = '\0';
        s_connected = true;
        s_republish = true;
        break;
    }
    case MQTT_EVENT_DISCONNECTED:
        if (s_connected) ESP_LOGW(TAG, "Disconnected from broker");
        s_connected = false;
        if (!s_error[0]) strlcpy(s_error, "not connected", sizeof(s_error));
        break;

    case MQTT_EVENT_ERROR:
        if (ev->error_handle->error_type == MQTT_ERROR_TYPE_CONNECTION_REFUSED) {
            snprintf(s_error, sizeof(s_error), "connection refused (code %d)",
                     ev->error_handle->connect_return_code);
        } else if (ev->error_handle->error_type == MQTT_ERROR_TYPE_TCP_TRANSPORT) {
            strlcpy(s_error, "broker unreachable", sizeof(s_error));
        }
        break;

    case MQTT_EVENT_DATA: {
        /* Values are small; ignore anything fragmented or oversized */
        char topic[128], value[64];
        if (ev->current_data_offset != 0 || ev->data_len != ev->total_data_len) break;
        if (ev->topic_len <= 0 || ev->topic_len >= (int)sizeof(topic)) break;
        if (ev->data_len >= (int)sizeof(value)) break;
        memcpy(topic, ev->topic, ev->topic_len);
        topic[ev->topic_len] = '\0';
        memcpy(value, ev->data, ev->data_len);
        value[ev->data_len] = '\0';
        handle_message(topic, value);
        break;
    }
    default:
        break;
    }
}

/* ------------------------------------------------------------------------ */
/* Client lifecycle (MQTT task)                                             */
/* ------------------------------------------------------------------------ */

static void client_stop(bool remove_discovery)
{
    if (!s_client) return;
    if (s_connected) {
        if (remove_discovery) clear_discovery(&s_cfg);
        char topic[64];
        snprintf(topic, sizeof(topic), "%s/status", s_cfg.mqtt.base_topic);
        esp_mqtt_client_publish(s_client, topic, "offline", 0, 1, true);
        vTaskDelay(pdMS_TO_TICKS(300));     /* let the outbox drain */
    }
    esp_mqtt_client_stop(s_client);
    esp_mqtt_client_destroy(s_client);
    s_client = NULL;
    s_connected = false;
}

static void client_start(void)
{
    static char will_topic[64];
    snprintf(will_topic, sizeof(will_topic), "%s/status", s_cfg.mqtt.base_topic);
    snprintf(s_set_prefix, sizeof(s_set_prefix), "%s/", s_cfg.mqtt.base_topic);

    esp_mqtt_client_config_t cfg = {
        .broker.address.uri = s_cfg.mqtt.uri,
        .credentials.client_id = s_device_id,
        .credentials.username = s_cfg.mqtt.user[0] ? s_cfg.mqtt.user : NULL,
        .credentials.authentication.password = s_cfg.mqtt.password[0] ? s_cfg.mqtt.password : NULL,
        .session.last_will = { .topic = will_topic, .msg = "offline", .qos = 1, .retain = 1 },
        .session.keepalive = 30,
        .network.reconnect_timeout_ms = 10000,
        .buffer = { .size = 1024, .out_size = 2048 },
        .outbox.limit = 32 * 1024,
        .task.stack_size = 6144,
    };
    s_client = esp_mqtt_client_init(&cfg);
    if (!s_client) {
        strlcpy(s_error, "invalid broker address", sizeof(s_error));
        return;
    }
    strlcpy(s_error, "connecting", sizeof(s_error));
    esp_mqtt_client_register_event(s_client, ESP_EVENT_ANY_ID, on_mqtt_event, NULL);
    esp_mqtt_client_start(s_client);
    ESP_LOGI(TAG, "Connecting to %s", s_cfg.mqtt.uri);
}

/* Reconnects if anything the client depends on has changed */
static void reconfigure(void)
{
    static client_cfg_t n;
    memset(&n, 0, sizeof(n));
    const settings_t *s = settings_lock();
    n.mqtt = s->mqtt;
    n.role = s->role;
    strlcpy(n.name, s->name, sizeof(n.name));
    const side_settings_t *sides[2] = { &s->inside, &s->outside };
    for (int i = 0; i < 2; i++) {
        if (s->role != ROLE_CAPTAIN || sides[i]->source != SRC_MQTT) continue;
        strlcpy(n.climate_topic[i][VAL_TEMP], sides[i]->temp, sizeof(n.climate_topic[i][0]));
        strlcpy(n.climate_topic[i][VAL_HUM], sides[i]->hum, sizeof(n.climate_topic[i][0]));
    }
    settings_unlock();

    if (memcmp(&n, &s_cfg, sizeof(n)) == 0) return;

    /* Topics move: remove the old discovery so HA has no stale entities */
    const bool moved = strcmp(n.mqtt.base_topic, s_cfg.mqtt.base_topic) != 0 ||
                       strcmp(n.mqtt.discovery_prefix, s_cfg.mqtt.discovery_prefix) != 0 ||
                       !n.mqtt.enabled;
    client_stop(moved);
    s_cfg = n;
    if (s_cfg.mqtt.enabled) client_start();
    else s_error[0] = '\0';
}

static void mqtt_task(void *arg)
{
    uint32_t rev = UINT32_MAX;
    char last_ip[16] = "";

    while (true) {
        vTaskDelay(pdMS_TO_TICKS(POLL_INTERVAL_MS));

        if (s_restart_req) {
            ESP_LOGW(TAG, "Restart requested via MQTT");
            client_stop(false);
            settings_flush();
            esp_restart();
        }
        if (rev != settings_rev()) {
            rev = settings_rev();
            reconfigure();
        }
        if (!s_client || !s_connected) continue;

        wifi_info_t net;
        wifi_get_info(&net);
        bool full = s_republish;
        s_republish = false;
        if (strcmp(net.ip, last_ip) != 0) {     /* configuration_url changed */
            strlcpy(last_ip, net.ip, sizeof(last_ip));
            full = true;
        }
        if (full) {
            char topic[64];
            publish_discovery();
            snprintf(topic, sizeof(topic), "%s/status", s_cfg.mqtt.base_topic);
            esp_mqtt_client_publish(s_client, topic, "online", 0, 1, true);
        }
        publish_states(full);
    }
}

void mqtt_ha_start(void)
{
    uint8_t mac[6];
    esp_read_mac(mac, ESP_MAC_WIFI_STA);
    snprintf(s_device_id, sizeof(s_device_id), "vent_intent_%02x%02x%02x", mac[3], mac[4], mac[5]);
    xTaskCreate(mqtt_task, "mqtt_ha", 6144, NULL, 4, NULL);
}
