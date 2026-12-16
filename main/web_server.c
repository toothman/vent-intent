// SPDX-License-Identifier: MIT
/*
 * Web UI and JSON API.
 *
 *   GET  /                    single page app (embedded, gzip)
 *   GET  /api/status          live status
 *   GET  /api/settings        all settings
 *   PATCH/POST /api/settings  partial update, same layout as GET
 *   GET  /api/history         last 24 h (captain)
 *   POST /api/boost           {"on": true|false}
 *   POST /api/test            {"speed": 0-100, "seconds": n}   own fan only
 *   GET  /api/wifi/scan       networks in range
 *   GET  /api/discover        other Vent Intent devices (mDNS)
 *   POST /api/crew/command    {"speed": 0-100, "captain": "name"}  captain -> crew
 *   POST /api/restart         restart
 *   POST /api/factory_reset   {"confirm":"RESET"}
 *   POST /api/ota             raw firmware image (.bin)
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_system.h"
#include "esp_http_server.h"
#include "esp_app_desc.h"
#include "esp_idf_version.h"
#include "esp_ota_ops.h"
#include "cJSON.h"
#include "settings.h"
#include "wifi.h"
#include "fan.h"
#include "climate.h"
#include "control.h"
#include "crew.h"
#include "history.h"
#include "mqtt_ha.h"
#include "web_server.h"

#define MAX_BODY       8192
#define OTA_CHUNK      4096

static const char *TAG = "web";

#define ASSET(sym) \
    extern const uint8_t sym##_start[] asm("_binary_" #sym "_start"); \
    extern const uint8_t sym##_end[]   asm("_binary_" #sym "_end")
ASSET(index_html_gz);
ASSET(app_js_gz);
ASSET(app_css_gz);
ASSET(vue_js_gz);

typedef struct {
    const uint8_t *start, *end;
    const char *type;
} asset_t;

static const asset_t k_index = { index_html_gz_start, index_html_gz_end, "text/html; charset=utf-8" };
static const asset_t k_js    = { app_js_gz_start, app_js_gz_end, "application/javascript" };
static const asset_t k_css   = { app_css_gz_start, app_css_gz_end, "text/css" };
static const asset_t k_vue   = { vue_js_gz_start, vue_js_gz_end, "application/javascript" };

static char s_etag[64];

/* ------------------------------------------------------------------------ */
/* Helpers                                                                  */
/* ------------------------------------------------------------------------ */

static esp_err_t send_json(httpd_req_t *req, cJSON *o)
{
    char *json = cJSON_PrintUnformatted(o);
    cJSON_Delete(o);
    if (!json) return httpd_resp_send_500(req);
    httpd_resp_set_type(req, "application/json");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    esp_err_t err = httpd_resp_sendstr(req, json);
    free(json);
    return err;
}

static esp_err_t send_error(httpd_req_t *req, const char *status, const char *msg)
{
    cJSON *o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "error", msg);
    httpd_resp_set_status(req, status);
    return send_json(req, o);
}

static esp_err_t send_ok(httpd_req_t *req)
{
    cJSON *o = cJSON_CreateObject();
    cJSON_AddBoolToObject(o, "ok", true);
    return send_json(req, o);
}

/* Reads and parses a small JSON body; returns NULL on error (response sent) */
static cJSON *read_json(httpd_req_t *req)
{
    if (req->content_len > MAX_BODY) {
        send_error(req, "413 Payload Too Large", "body too large");
        return NULL;
    }
    char *buf = malloc(req->content_len + 1);
    if (!buf) {
        httpd_resp_send_500(req);
        return NULL;
    }
    size_t off = 0;
    while (off < req->content_len) {
        int n = httpd_req_recv(req, buf + off, req->content_len - off);
        if (n == HTTPD_SOCK_ERR_TIMEOUT) continue;
        if (n <= 0) {
            free(buf);
            send_error(req, "400 Bad Request", "incomplete body");
            return NULL;
        }
        off += n;
    }
    buf[off] = '\0';
    cJSON *obj = cJSON_Parse(buf);
    free(buf);
    if (!obj) send_error(req, "400 Bad Request", "invalid JSON");
    return obj;
}

static void restart_cb(void *arg)
{
    settings_flush();
    esp_restart();
}

/* Restarts shortly after the response has been sent */
static void schedule_restart(void)
{
    static esp_timer_handle_t t;
    if (!t) {
        const esp_timer_create_args_t args = { .callback = restart_cb, .name = "restart" };
        esp_timer_create(&args, &t);
    }
    esp_timer_start_once(t, 800 * 1000);
}

/* NaN becomes null, everything else is rounded to one decimal */
static void add_num1(cJSON *o, const char *key, float v)
{
    if (isnan(v)) cJSON_AddNullToObject(o, key);
    else cJSON_AddNumberToObject(o, key, round((double)v * 10) / 10);
}

/* ------------------------------------------------------------------------ */
/* Static assets                                                            */
/* ------------------------------------------------------------------------ */

static esp_err_t asset_handler(httpd_req_t *req)
{
    const asset_t *a = req->user_ctx;
    char inm[64];
    if (httpd_req_get_hdr_value_str(req, "If-None-Match", inm, sizeof(inm)) == ESP_OK &&
        strcmp(inm, s_etag) == 0) {
        httpd_resp_set_status(req, "304 Not Modified");
        return httpd_resp_send(req, NULL, 0);
    }
    httpd_resp_set_type(req, a->type);
    httpd_resp_set_hdr(req, "Content-Encoding", "gzip");
    httpd_resp_set_hdr(req, "Cache-Control", "no-cache");
    httpd_resp_set_hdr(req, "ETag", s_etag);
    return httpd_resp_send(req, (const char *)a->start, a->end - a->start);
}

/* Unknown URLs lead to the UI; this is also what makes phones open the
 * setup page when they join the access point (captive portal).           */
static esp_err_t not_found_handler(httpd_req_t *req, httpd_err_code_t err)
{
    if (!strncmp(req->uri, "/api/", 5)) return send_error(req, "404 Not Found", "unknown API");
    wifi_info_t net;
    wifi_get_info(&net);
    httpd_resp_set_status(req, "302 Found");
    httpd_resp_set_hdr(req, "Location", net.ap_active && !net.connected ? "http://192.168.4.1/" : "/");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    return httpd_resp_send(req, NULL, 0);
}

/* ------------------------------------------------------------------------ */
/* Status                                                                   */
/* ------------------------------------------------------------------------ */

static void add_fan(cJSON *o, const fan_status_t *f)
{
    cJSON_AddNumberToObject(o, "speed", f->speed);
    cJSON_AddNumberToObject(o, "rpm", f->rpm);
    cJSON_AddBoolToObject(o, "running", f->running);
}

static void add_side(cJSON *root, const char *key, const climate_side_t *c)
{
    cJSON *o = cJSON_AddObjectToObject(root, key);
    cJSON_AddBoolToObject(o, "valid", c->valid);
    cJSON_AddStringToObject(o, "source", k_source_tokens[c->source]);
    add_num1(o, "t", c->t);
    add_num1(o, "rh", c->rh);
    add_num1(o, "dp", c->dp);
    add_num1(o, "ah", c->ah);
    cJSON_AddNumberToObject(o, "age_s", c->age_s);
    cJSON_AddStringToObject(o, "error", c->error);
}

static esp_err_t status_handler(httpd_req_t *req)
{
    const esp_app_desc_t *app = esp_app_get_description();
    wifi_info_t net;
    wifi_get_info(&net);
    fan_status_t fan;
    fan_get(&fan);
    control_status_t ctl;
    control_get(&ctl);

    cJSON *o = cJSON_CreateObject(), *sub;
    cJSON_AddStringToObject(o, "fw", app->version);
    cJSON_AddStringToObject(o, "idf", esp_get_idf_version());
    cJSON_AddNumberToObject(o, "uptime_s", (double)(esp_timer_get_time() / 1000000));
    cJSON_AddNumberToObject(o, "heap_free", esp_get_free_heap_size());
    cJSON_AddNumberToObject(o, "settings_rev", settings_rev());
    cJSON_AddBoolToObject(o, "restart_required", settings_restart_required());

    const settings_t *s = settings_lock();
    const int role = s->role, crew_count = s->crew_count;
    static crew_member_t members[MAX_CREW];     /* httpd runs one handler at a time */
    memcpy(members, s->crew, sizeof(members));
    cJSON_AddStringToObject(o, "name", s->name);
    cJSON_AddStringToObject(o, "role", k_role_tokens[role]);
    cJSON_AddStringToObject(o, "mode", k_mode_tokens[s->ctl.mode]);
    cJSON_AddNumberToObject(o, "manual_speed", s->ctl.manual_speed);
    const int local_dir = s->fan.dir, local_trim = s->fan.trim;
    settings_unlock();

    sub = cJSON_AddObjectToObject(o, "net");
    cJSON_AddBoolToObject(sub, "connected", net.connected);
    cJSON_AddBoolToObject(sub, "ap", net.ap_active);
    cJSON_AddStringToObject(sub, "ap_ssid", net.ap_ssid);
    cJSON_AddStringToObject(sub, "ssid", net.ssid);
    cJSON_AddStringToObject(sub, "ip", net.ip);
    cJSON_AddStringToObject(sub, "mac", net.mac);
    cJSON_AddStringToObject(sub, "hostname", net.hostname);
    cJSON_AddNumberToObject(sub, "rssi", net.rssi);

    sub = cJSON_AddObjectToObject(o, "fan");
    add_fan(sub, &fan);
    cJSON_AddBoolToObject(sub, "has_tach", fan.has_tach);
    cJSON_AddBoolToObject(sub, "has_pwm", fan.has_pwm);
    cJSON_AddStringToObject(sub, "dir", k_dir_tokens[local_dir]);
    cJSON_AddNumberToObject(sub, "trim", local_trim);

    sub = cJSON_AddObjectToObject(o, "control");
    cJSON_AddNumberToObject(sub, "target", ctl.target);
    cJSON_AddStringToObject(sub, "reason", k_reason_tokens[ctl.reason]);
    cJSON_AddBoolToObject(sub, "quiet_now", ctl.quiet_now);
    cJSON_AddBoolToObject(sub, "time_valid", ctl.time_valid);
    add_num1(sub, "dp_diff", ctl.dp_diff);
    cJSON_AddNumberToObject(sub, "boost_left_s", ctl.boost_left_s);
    cJSON_AddNumberToObject(sub, "test_left_s", ctl.test_left_s);
    cJSON_AddNumberToObject(sub, "cmd_age_s", ctl.cmd_age_s);
    cJSON_AddStringToObject(sub, "captain", ctl.captain);

    if (role == ROLE_CAPTAIN) {
        climate_side_t in, out;
        climate_get(&in, &out);
        add_side(o, "inside", &in);
        add_side(o, "outside", &out);

        cJSON *crew = cJSON_AddArrayToObject(o, "crew");
        for (int i = 0; i < crew_count; i++) {
            crew_status_t st;
            crew_get(i, &st);
            cJSON *m = cJSON_CreateObject();
            cJSON_AddStringToObject(m, "host", members[i].host);
            cJSON_AddStringToObject(m, "name", members[i].name);
            cJSON_AddStringToObject(m, "dir", k_dir_tokens[members[i].dir]);
            cJSON_AddBoolToObject(m, "enabled", members[i].enabled);
            cJSON_AddBoolToObject(m, "online", st.online);
            cJSON_AddNumberToObject(m, "speed", st.speed);
            cJSON_AddNumberToObject(m, "rpm", st.rpm);
            cJSON_AddBoolToObject(m, "running", st.running);
            cJSON_AddNumberToObject(m, "rssi", st.rssi);
            cJSON_AddNumberToObject(m, "age_s", st.age_s);
            cJSON_AddStringToObject(m, "ip", st.ip);
            cJSON_AddStringToObject(m, "fw", st.fw);
            cJSON_AddStringToObject(m, "error", st.error);
            cJSON_AddItemToArray(crew, m);
        }
    }

    bool m_enabled, m_connected;
    char m_err[64];
    mqtt_ha_get_status(&m_enabled, &m_connected, m_err, sizeof(m_err));
    sub = cJSON_AddObjectToObject(o, "mqtt");
    cJSON_AddBoolToObject(sub, "enabled", m_enabled);
    cJSON_AddBoolToObject(sub, "connected", m_connected);
    cJSON_AddStringToObject(sub, "error", m_err);
    return send_json(req, o);
}

/* ------------------------------------------------------------------------ */
/* Settings and actions                                                     */
/* ------------------------------------------------------------------------ */

static esp_err_t send_settings(httpd_req_t *req)
{
    cJSON *o = settings_to_json(false);
    cJSON_AddNumberToObject(o, "settings_rev", settings_rev());
    cJSON_AddBoolToObject(o, "restart_required", settings_restart_required());
    cJSON_AddNumberToObject(o, "max_crew", MAX_CREW);
    return send_json(req, o);
}

static esp_err_t settings_get_handler(httpd_req_t *req) { return send_settings(req); }

static esp_err_t settings_patch_handler(httpd_req_t *req)
{
    cJSON *obj = read_json(req);
    if (!obj) return ESP_OK;
    char err[96] = "";
    esp_err_t r = settings_apply_json(obj, err, sizeof(err));
    cJSON_Delete(obj);
    if (r != ESP_OK) return send_error(req, "400 Bad Request", err);
    climate_refresh();
    crew_notify();
    return send_settings(req);
}

static esp_err_t boost_handler(httpd_req_t *req)
{
    cJSON *obj = read_json(req);
    if (!obj) return ESP_OK;
    control_boost(cJSON_IsTrue(cJSON_GetObjectItem(obj, "on")));
    cJSON_Delete(obj);
    return send_ok(req);
}

static esp_err_t test_handler(httpd_req_t *req)
{
    cJSON *obj = read_json(req);
    if (!obj) return ESP_OK;
    const cJSON *speed = cJSON_GetObjectItem(obj, "speed");
    const cJSON *secs = cJSON_GetObjectItem(obj, "seconds");
    control_test(cJSON_IsNumber(speed) ? speed->valueint : 0,
                 cJSON_IsNumber(secs) ? secs->valueint : 0);
    cJSON_Delete(obj);
    return send_ok(req);
}

static esp_err_t crew_command_handler(httpd_req_t *req)
{
    cJSON *obj = read_json(req);
    if (!obj) return ESP_OK;

    const settings_t *s = settings_lock();
    const int role = s->role;
    char name[32];
    strlcpy(name, s->name, sizeof(name));
    settings_unlock();

    const cJSON *speed = cJSON_GetObjectItem(obj, "speed");
    const cJSON *captain = cJSON_GetObjectItem(obj, "captain");
    if (role != ROLE_CREW) {
        cJSON_Delete(obj);
        return send_error(req, "409 Conflict", "device is a captain, not crew");
    }
    if (!cJSON_IsNumber(speed)) {
        cJSON_Delete(obj);
        return send_error(req, "400 Bad Request", "speed missing");
    }
    control_command(speed->valueint, cJSON_IsString(captain) ? captain->valuestring : "");
    cJSON_Delete(obj);

    fan_status_t fan;
    fan_get(&fan);
    wifi_info_t net;
    wifi_get_info(&net);
    cJSON *o = cJSON_CreateObject();
    cJSON_AddBoolToObject(o, "ok", true);
    cJSON_AddStringToObject(o, "name", name);
    cJSON_AddStringToObject(o, "fw", esp_app_get_description()->version);
    cJSON_AddNumberToObject(o, "rssi", net.rssi);
    add_fan(o, &fan);
    return send_json(req, o);
}

static esp_err_t scan_handler(httpd_req_t *req) { return send_json(req, wifi_scan()); }

static esp_err_t discover_handler(httpd_req_t *req) { return send_json(req, crew_discover()); }

static esp_err_t history_handler(httpd_req_t *req) { return history_send(req); }

static esp_err_t restart_handler(httpd_req_t *req)
{
    ESP_LOGW(TAG, "Restart requested");
    send_ok(req);
    schedule_restart();
    return ESP_OK;
}

static esp_err_t factory_reset_handler(httpd_req_t *req)
{
    cJSON *obj = read_json(req);
    if (!obj) return ESP_OK;
    const cJSON *c = cJSON_GetObjectItem(obj, "confirm");
    const bool ok = cJSON_IsString(c) && !strcmp(c->valuestring, "RESET");
    cJSON_Delete(obj);
    if (!ok) return send_error(req, "400 Bad Request", "confirmation missing");

    send_ok(req);
    vTaskDelay(pdMS_TO_TICKS(500));
    settings_factory_reset();
    return ESP_OK;
}

static esp_err_t ota_handler(httpd_req_t *req)
{
    const esp_partition_t *part = esp_ota_get_next_update_partition(NULL);
    if (!part) return send_error(req, "500 Internal Server Error", "no OTA partition");
    if (req->content_len == 0 || req->content_len > part->size) {
        return send_error(req, "400 Bad Request", "invalid image size");
    }

    char *buf = malloc(OTA_CHUNK);
    if (!buf) return httpd_resp_send_500(req);

    esp_ota_handle_t ota;
    esp_err_t err = esp_ota_begin(part, OTA_WITH_SEQUENTIAL_WRITES, &ota);
    if (err != ESP_OK) {
        free(buf);
        return send_error(req, "500 Internal Server Error", esp_err_to_name(err));
    }
    ESP_LOGI(TAG, "OTA: writing %u bytes to %s", (unsigned)req->content_len, part->label);

    size_t remaining = req->content_len;
    bool first = true;
    while (remaining > 0) {
        int n = httpd_req_recv(req, buf, remaining < OTA_CHUNK ? remaining : OTA_CHUNK);
        if (n == HTTPD_SOCK_ERR_TIMEOUT) continue;
        if (n <= 0) { err = ESP_FAIL; break; }
        if (first) {
            first = false;
            if ((uint8_t)buf[0] != 0xE9) { err = ESP_ERR_OTA_VALIDATE_FAILED; break; }
        }
        if ((err = esp_ota_write(ota, buf, n)) != ESP_OK) break;
        remaining -= n;
    }
    free(buf);

    if (err != ESP_OK) {
        esp_ota_abort(ota);
        ESP_LOGE(TAG, "OTA failed: %s", esp_err_to_name(err));
        return send_error(req, "400 Bad Request",
                          err == ESP_ERR_OTA_VALIDATE_FAILED ? "not a firmware image"
                                                             : esp_err_to_name(err));
    }
    if ((err = esp_ota_end(ota)) != ESP_OK ||
        (err = esp_ota_set_boot_partition(part)) != ESP_OK) {
        ESP_LOGE(TAG, "OTA failed: %s", esp_err_to_name(err));
        return send_error(req, "400 Bad Request",
                          err == ESP_ERR_OTA_VALIDATE_FAILED ? "image is corrupt"
                                                             : esp_err_to_name(err));
    }
    ESP_LOGI(TAG, "OTA complete, restarting");
    send_ok(req);
    schedule_restart();
    return ESP_OK;
}

/* ------------------------------------------------------------------------ */

void web_server_start(void)
{
    snprintf(s_etag, sizeof(s_etag), "\"%s-%s\"", esp_app_get_description()->version,
             esp_app_get_description()->time);

    httpd_config_t cfg = HTTPD_DEFAULT_CONFIG();
    cfg.server_port = WEB_PORT;
    cfg.stack_size = 8192;
    cfg.task_priority = 5;
    cfg.max_open_sockets = 7;
    cfg.max_uri_handlers = 24;
    cfg.lru_purge_enable = true;
    cfg.recv_wait_timeout = 10;
    cfg.send_wait_timeout = 10;

    httpd_handle_t server = NULL;
    if (httpd_start(&server, &cfg) != ESP_OK) {
        ESP_LOGE(TAG, "Cannot start web server");
        return;
    }

    const httpd_uri_t routes[] = {
        { .uri = "/",                  .method = HTTP_GET,   .handler = asset_handler, .user_ctx = (void *)&k_index },
        { .uri = "/index.html",        .method = HTTP_GET,   .handler = asset_handler, .user_ctx = (void *)&k_index },
        { .uri = "/app.js",            .method = HTTP_GET,   .handler = asset_handler, .user_ctx = (void *)&k_js },
        { .uri = "/app.css",           .method = HTTP_GET,   .handler = asset_handler, .user_ctx = (void *)&k_css },
        { .uri = "/vue.js",            .method = HTTP_GET,   .handler = asset_handler, .user_ctx = (void *)&k_vue },
        { .uri = "/api/status",        .method = HTTP_GET,   .handler = status_handler },
        { .uri = "/api/settings",      .method = HTTP_GET,   .handler = settings_get_handler },
        { .uri = "/api/settings",      .method = HTTP_PATCH, .handler = settings_patch_handler },
        { .uri = "/api/settings",      .method = HTTP_POST,  .handler = settings_patch_handler },
        { .uri = "/api/history",       .method = HTTP_GET,   .handler = history_handler },
        { .uri = "/api/boost",         .method = HTTP_POST,  .handler = boost_handler },
        { .uri = "/api/test",          .method = HTTP_POST,  .handler = test_handler },
        { .uri = "/api/wifi/scan",     .method = HTTP_GET,   .handler = scan_handler },
        { .uri = "/api/discover",      .method = HTTP_GET,   .handler = discover_handler },
        { .uri = "/api/crew/command",  .method = HTTP_POST,  .handler = crew_command_handler },
        { .uri = "/api/restart",       .method = HTTP_POST,  .handler = restart_handler },
        { .uri = "/api/factory_reset", .method = HTTP_POST,  .handler = factory_reset_handler },
        { .uri = "/api/ota",           .method = HTTP_POST,  .handler = ota_handler },
    };
    for (size_t i = 0; i < sizeof(routes) / sizeof(routes[0]); i++) {
        httpd_register_uri_handler(server, &routes[i]);
    }
    httpd_register_err_handler(server, HTTPD_404_NOT_FOUND, not_found_handler);
    ESP_LOGI(TAG, "Web server on port %d", WEB_PORT);
}
