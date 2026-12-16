// SPDX-License-Identifier: MIT
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>
#include <math.h>
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_system.h"
#include "esp_mac.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "settings.h"

#define NVS_NAMESPACE   "vi"
#define NVS_KEY         "settings"
#define SAVE_DELAY_MS   1500

static const char *TAG = "settings";

const char *const k_role_tokens[2]   = { "captain", "crew" };
const char *const k_mode_tokens[3]   = { "off", "auto", "manual" };
const char *const k_source_tokens[4] = { "none", "ha", "mqtt", "weather" };
const char *const k_dir_tokens[2]    = { "in", "out" };

static settings_t s_set;            /* current values                */
static settings_t s_boot;           /* values the device booted with */
static settings_t s_work;           /* scratch copy while applying   */
static SemaphoreHandle_t s_lock;
static volatile uint32_t s_rev;
static volatile bool s_dirty;
static volatile int64_t s_dirty_since_ms;

/* ------------------------------------------------------------------------ */
/* Defaults                                                                 */
/* ------------------------------------------------------------------------ */

static void set_defaults(settings_t *s)
{
    uint8_t mac[6] = { 0 };
    esp_read_mac(mac, ESP_MAC_WIFI_STA);

    memset(s, 0, sizeof(*s));
    snprintf(s->name, sizeof(s->name), "Vent Intent %02X%02X", mac[4], mac[5]);
    snprintf(s->hostname, sizeof(s->hostname), "vent-intent-%02x%02x", mac[4], mac[5]);
    s->role = ROLE_CAPTAIN;
    strlcpy(s->tz, "CET-1CEST,M3.5.0,M10.5.0/3", sizeof(s->tz));

    s->fan = (fan_settings_t) {
        .pin_pwm = DEFAULT_PIN_PWM, .pin_tach = DEFAULT_PIN_TACH, .pin_power = DEFAULT_PIN_POWER,
        .tach_ppr = 2, .min_pwm = 0, .invert = false, .dir = DIR_OUT, .trim = 100,
        .failsafe_s = 120,
    };
    s->ctl = (control_settings_t) {
        .mode = MODE_AUTO, .manual_speed = 50,
        .target_rh = 60, .rh_hyst = 3,
        .dp_on = 3.0f, .dp_off = 1.5f, .dp_full = 8.0f,
        .min_temp_in = 8, .min_temp_out = -5,
        .speed_min = 30, .speed_max = 100,
        .boost_min = 30, .stale_min = 45,
        .quiet = false, .quiet_from = 22 * 60, .quiet_to = 7 * 60, .quiet_max = 40,
    };
    s->inside.source = SRC_NONE;
    s->outside.source = SRC_WEATHER;
    strlcpy(s->ha_url, "http://homeassistant.local:8123", sizeof(s->ha_url));
    s->lat = 53.55f;
    s->lon = 10.0f;
    strlcpy(s->place, "Hamburg", sizeof(s->place));

    s->mqtt.enabled = false;
    strlcpy(s->mqtt.uri, "mqtt://homeassistant.local:1883", sizeof(s->mqtt.uri));
    strlcpy(s->mqtt.base_topic, s->hostname, sizeof(s->mqtt.base_topic));
    strlcpy(s->mqtt.discovery_prefix, "homeassistant", sizeof(s->mqtt.discovery_prefix));
}

/* ------------------------------------------------------------------------ */
/* JSON -> struct                                                           */
/* ------------------------------------------------------------------------ */

static void js_str(const cJSON *o, const char *k, char *dst, size_t n)
{
    const cJSON *v = cJSON_GetObjectItem(o, k);
    if (cJSON_IsString(v)) strlcpy(dst, v->valuestring, n);
}

/* "" keeps the stored secret, null clears it */
static void js_secret(const cJSON *o, const char *k, char *dst, size_t n)
{
    const cJSON *v = cJSON_GetObjectItem(o, k);
    if (cJSON_IsNull(v)) dst[0] = '\0';
    else if (cJSON_IsString(v) && v->valuestring[0]) strlcpy(dst, v->valuestring, n);
}

static void js_int(const cJSON *o, const char *k, int *dst, int lo, int hi)
{
    const cJSON *v = cJSON_GetObjectItem(o, k);
    if (!cJSON_IsNumber(v) || isnan(v->valuedouble)) return;
    double d = round(v->valuedouble);
    *dst = d < lo ? lo : d > hi ? hi : (int)d;
}

static void js_float(const cJSON *o, const char *k, float *dst, float lo, float hi)
{
    const cJSON *v = cJSON_GetObjectItem(o, k);
    if (!cJSON_IsNumber(v) || isnan(v->valuedouble)) return;
    double d = v->valuedouble;
    *dst = d < lo ? lo : d > hi ? hi : (float)d;
}

static void js_bool(const cJSON *o, const char *k, bool *dst)
{
    const cJSON *v = cJSON_GetObjectItem(o, k);
    if (cJSON_IsBool(v)) *dst = cJSON_IsTrue(v);
}

static bool js_enum(const cJSON *o, const char *k, int *dst, const char *const *tokens, int n)
{
    const cJSON *v = cJSON_GetObjectItem(o, k);
    if (!v) return true;
    if (!cJSON_IsString(v)) return false;
    for (int i = 0; i < n; i++) {
        if (!strcmp(v->valuestring, tokens[i])) {
            *dst = i;
            return true;
        }
    }
    return false;
}

static bool valid_hostname(const char *v)
{
    size_t n = strlen(v);
    if (n == 0 || n > 31 || v[0] == '-' || v[n - 1] == '-') return false;
    for (size_t i = 0; i < n; i++) {
        if (!isalnum((unsigned char)v[i]) && v[i] != '-') return false;
    }
    return true;
}

static bool valid_topic(const char *v)
{
    if (!v[0] || v[0] == '/' || v[strlen(v) - 1] == '/') return false;
    for (const char *p = v; *p; p++) {
        if (*p == '+' || *p == '#' || *p == ' ') return false;
    }
    return true;
}

/* GPIOs a fan signal may use on an ESP32 */
static bool valid_pin(int pin, bool output)
{
    if (pin == -1) return true;
    if (pin < 0 || pin > 39) return false;
    if (pin >= 6 && pin <= 11) return false;            /* SPI flash   */
    if (pin == 1 || pin == 3) return false;             /* serial console */
    /* Strapping pins: a fan's pull-up or the MOSFET driver on one of these
     * can keep the ESP32 from booting (GPIO 12 selects the flash voltage). */
    if (pin == 0 || pin == 2 || pin == 12 || pin == 15) return false;
    if (pin == 20 || pin == 24 || (pin >= 28 && pin <= 31)) return false;
    if (output && pin >= 34) return false;              /* input only  */
    return true;
}

#define FAIL(...) do { snprintf(err, errlen, __VA_ARGS__); return ESP_ERR_INVALID_ARG; } while (0)

static esp_err_t parse_side(const cJSON *o, side_settings_t *side, bool outside,
                            char *err, size_t errlen)
{
    if (!cJSON_IsObject(o)) return ESP_OK;
    if (!js_enum(o, "source", &side->source, k_source_tokens, 4)) FAIL("invalid source");
    if (!outside && side->source == SRC_WEATHER) FAIL("weather is an outside source");
    js_str(o, "temp", side->temp, sizeof(side->temp));
    js_str(o, "hum", side->hum, sizeof(side->hum));
    return ESP_OK;
}

static esp_err_t parse(const cJSON *root, settings_t *s, char *err, size_t errlen)
{
    const cJSON *o;

    if (cJSON_IsObject(o = cJSON_GetObjectItem(root, "device"))) {
        js_str(o, "name", s->name, sizeof(s->name));
        js_str(o, "hostname", s->hostname, sizeof(s->hostname));
        js_str(o, "tz", s->tz, sizeof(s->tz));
        if (!js_enum(o, "role", &s->role, k_role_tokens, 2)) FAIL("invalid role");
        if (!s->name[0]) FAIL("name must not be empty");
        if (!valid_hostname(s->hostname)) FAIL("invalid hostname (a-z, 0-9, -)");
    }
    if (cJSON_IsObject(o = cJSON_GetObjectItem(root, "wifi"))) {
        js_str(o, "ssid", s->wifi_ssid, sizeof(s->wifi_ssid));
        js_secret(o, "password", s->wifi_password, sizeof(s->wifi_password));
        size_t n = strlen(s->wifi_password);
        if (n > 0 && n < 8) FAIL("Wi-Fi password needs at least 8 characters");
    }
    if (cJSON_IsObject(o = cJSON_GetObjectItem(root, "fan"))) {
        fan_settings_t *f = &s->fan;
        js_int(o, "pin_pwm", &f->pin_pwm, -1, 39);
        js_int(o, "pin_tach", &f->pin_tach, -1, 39);
        js_int(o, "pin_power", &f->pin_power, -1, 39);
        js_int(o, "tach_ppr", &f->tach_ppr, 1, 8);
        js_int(o, "min_pwm", &f->min_pwm, 0, 90);
        js_bool(o, "invert", &f->invert);
        js_int(o, "trim", &f->trim, 10, 100);
        js_int(o, "failsafe_s", &f->failsafe_s, 0, 3600);
        if (!js_enum(o, "dir", &f->dir, k_dir_tokens, 2)) FAIL("invalid direction");
        if (!valid_pin(f->pin_pwm, true)) FAIL("GPIO %d cannot be used for PWM", f->pin_pwm);
        if (!valid_pin(f->pin_power, true)) FAIL("GPIO %d cannot be used as output", f->pin_power);
        if (!valid_pin(f->pin_tach, false)) FAIL("GPIO %d cannot be used for the tacho", f->pin_tach);
        if ((f->pin_pwm >= 0 && (f->pin_pwm == f->pin_tach || f->pin_pwm == f->pin_power)) ||
            (f->pin_tach >= 0 && f->pin_tach == f->pin_power)) {
            FAIL("every signal needs its own GPIO");
        }
    }
    if (cJSON_IsObject(o = cJSON_GetObjectItem(root, "control"))) {
        control_settings_t *c = &s->ctl;
        if (!js_enum(o, "mode", &c->mode, k_mode_tokens, 3)) FAIL("invalid mode");
        js_int(o, "manual_speed", &c->manual_speed, 0, 100);
        js_float(o, "target_rh", &c->target_rh, 20, 95);
        js_float(o, "rh_hyst", &c->rh_hyst, 0, 20);
        js_float(o, "dp_on", &c->dp_on, 0, 20);
        js_float(o, "dp_off", &c->dp_off, -5, 20);
        js_float(o, "dp_full", &c->dp_full, 0, 30);
        js_float(o, "min_temp_in", &c->min_temp_in, -20, 30);
        js_float(o, "min_temp_out", &c->min_temp_out, -40, 30);
        js_int(o, "speed_min", &c->speed_min, 1, 100);
        js_int(o, "speed_max", &c->speed_max, 1, 100);
        js_int(o, "boost_min", &c->boost_min, 1, 240);
        js_int(o, "stale_min", &c->stale_min, 5, 720);
        js_bool(o, "quiet", &c->quiet);
        js_int(o, "quiet_from", &c->quiet_from, 0, 1439);
        js_int(o, "quiet_to", &c->quiet_to, 0, 1439);
        js_int(o, "quiet_max", &c->quiet_max, 0, 100);
        if (c->dp_off > c->dp_on) c->dp_off = c->dp_on;
        if (c->dp_full < c->dp_on) c->dp_full = c->dp_on;
        if (c->speed_max < c->speed_min) c->speed_max = c->speed_min;
    }
    esp_err_t r;
    if ((r = parse_side(cJSON_GetObjectItem(root, "inside"), &s->inside, false, err, errlen)) != ESP_OK ||
        (r = parse_side(cJSON_GetObjectItem(root, "outside"), &s->outside, true, err, errlen)) != ESP_OK) {
        return r;
    }
    if (cJSON_IsObject(o = cJSON_GetObjectItem(root, "ha"))) {
        js_str(o, "url", s->ha_url, sizeof(s->ha_url));
        js_secret(o, "token", s->ha_token, sizeof(s->ha_token));
        size_t n = strlen(s->ha_url);
        while (n > 0 && s->ha_url[n - 1] == '/') s->ha_url[--n] = '\0';
        if (n && strncmp(s->ha_url, "http://", 7) && strncmp(s->ha_url, "https://", 8)) {
            FAIL("Home Assistant URL must start with http:// or https://");
        }
    }
    if (cJSON_IsObject(o = cJSON_GetObjectItem(root, "weather"))) {
        js_float(o, "lat", &s->lat, -90, 90);
        js_float(o, "lon", &s->lon, -180, 180);
        js_str(o, "place", s->place, sizeof(s->place));
    }
    if (cJSON_IsObject(o = cJSON_GetObjectItem(root, "mqtt"))) {
        mqtt_settings_t *m = &s->mqtt;
        js_bool(o, "enabled", &m->enabled);
        js_str(o, "uri", m->uri, sizeof(m->uri));
        js_str(o, "user", m->user, sizeof(m->user));
        js_secret(o, "password", m->password, sizeof(m->password));
        js_str(o, "base_topic", m->base_topic, sizeof(m->base_topic));
        js_str(o, "discovery_prefix", m->discovery_prefix, sizeof(m->discovery_prefix));
        if (strncmp(m->uri, "mqtt://", 7) && strncmp(m->uri, "mqtts://", 8)) {
            FAIL("broker must start with mqtt:// or mqtts://");
        }
        if (!valid_topic(m->base_topic)) FAIL("invalid base topic");
        if (!valid_topic(m->discovery_prefix)) FAIL("invalid discovery prefix");
    }
    if (cJSON_IsArray(o = cJSON_GetObjectItem(root, "crew"))) {
        int n = 0;
        const cJSON *it;
        crew_member_t list[MAX_CREW];
        memset(list, 0, sizeof(list));
        cJSON_ArrayForEach(it, o) {
            if (n >= MAX_CREW) FAIL("at most %d crew members", MAX_CREW);
            crew_member_t *m = &list[n];
            m->trim = 100;
            m->enabled = true;
            m->dir = DIR_IN;
            js_str(it, "host", m->host, sizeof(m->host));
            js_str(it, "name", m->name, sizeof(m->name));
            js_int(it, "trim", &m->trim, 10, 100);
            js_bool(it, "enabled", &m->enabled);
            if (!js_enum(it, "dir", &m->dir, k_dir_tokens, 2)) FAIL("invalid direction");
            if (!m->host[0] || strchr(m->host, '/') || strchr(m->host, ' ')) {
                FAIL("crew member needs a host name or IP address");
            }
            if (!m->name[0]) strlcpy(m->name, m->host, sizeof(m->name));
            n++;
        }
        memcpy(s->crew, list, sizeof(list));
        s->crew_count = n;
    }
    return ESP_OK;
}

/* ------------------------------------------------------------------------ */
/* struct -> JSON                                                           */
/* ------------------------------------------------------------------------ */

static double r2(float v) { return round((double)v * 100.0) / 100.0; }

static void add_secret(cJSON *o, const char *key, const char *value, bool with_secrets)
{
    char flag[32];
    snprintf(flag, sizeof(flag), "%s_set", key);
    cJSON_AddStringToObject(o, key, with_secrets ? value : "");
    if (!with_secrets) cJSON_AddBoolToObject(o, flag, value[0] != '\0');
}

static void add_side(cJSON *root, const char *key, const side_settings_t *side)
{
    cJSON *o = cJSON_AddObjectToObject(root, key);
    cJSON_AddStringToObject(o, "source", k_source_tokens[side->source]);
    cJSON_AddStringToObject(o, "temp", side->temp);
    cJSON_AddStringToObject(o, "hum", side->hum);
}

static cJSON *to_json(const settings_t *s, bool with_secrets)
{
    cJSON *root = cJSON_CreateObject(), *o;

    o = cJSON_AddObjectToObject(root, "device");
    cJSON_AddStringToObject(o, "name", s->name);
    cJSON_AddStringToObject(o, "hostname", s->hostname);
    cJSON_AddStringToObject(o, "role", k_role_tokens[s->role]);
    cJSON_AddStringToObject(o, "tz", s->tz);

    o = cJSON_AddObjectToObject(root, "wifi");
    cJSON_AddStringToObject(o, "ssid", s->wifi_ssid);
    add_secret(o, "password", s->wifi_password, with_secrets);

    o = cJSON_AddObjectToObject(root, "fan");
    cJSON_AddNumberToObject(o, "pin_pwm", s->fan.pin_pwm);
    cJSON_AddNumberToObject(o, "pin_tach", s->fan.pin_tach);
    cJSON_AddNumberToObject(o, "pin_power", s->fan.pin_power);
    cJSON_AddNumberToObject(o, "tach_ppr", s->fan.tach_ppr);
    cJSON_AddNumberToObject(o, "min_pwm", s->fan.min_pwm);
    cJSON_AddBoolToObject(o, "invert", s->fan.invert);
    cJSON_AddStringToObject(o, "dir", k_dir_tokens[s->fan.dir]);
    cJSON_AddNumberToObject(o, "trim", s->fan.trim);
    cJSON_AddNumberToObject(o, "failsafe_s", s->fan.failsafe_s);

    o = cJSON_AddObjectToObject(root, "control");
    const control_settings_t *c = &s->ctl;
    cJSON_AddStringToObject(o, "mode", k_mode_tokens[c->mode]);
    cJSON_AddNumberToObject(o, "manual_speed", c->manual_speed);
    cJSON_AddNumberToObject(o, "target_rh", r2(c->target_rh));
    cJSON_AddNumberToObject(o, "rh_hyst", r2(c->rh_hyst));
    cJSON_AddNumberToObject(o, "dp_on", r2(c->dp_on));
    cJSON_AddNumberToObject(o, "dp_off", r2(c->dp_off));
    cJSON_AddNumberToObject(o, "dp_full", r2(c->dp_full));
    cJSON_AddNumberToObject(o, "min_temp_in", r2(c->min_temp_in));
    cJSON_AddNumberToObject(o, "min_temp_out", r2(c->min_temp_out));
    cJSON_AddNumberToObject(o, "speed_min", c->speed_min);
    cJSON_AddNumberToObject(o, "speed_max", c->speed_max);
    cJSON_AddNumberToObject(o, "boost_min", c->boost_min);
    cJSON_AddNumberToObject(o, "stale_min", c->stale_min);
    cJSON_AddBoolToObject(o, "quiet", c->quiet);
    cJSON_AddNumberToObject(o, "quiet_from", c->quiet_from);
    cJSON_AddNumberToObject(o, "quiet_to", c->quiet_to);
    cJSON_AddNumberToObject(o, "quiet_max", c->quiet_max);

    add_side(root, "inside", &s->inside);
    add_side(root, "outside", &s->outside);

    o = cJSON_AddObjectToObject(root, "ha");
    cJSON_AddStringToObject(o, "url", s->ha_url);
    add_secret(o, "token", s->ha_token, with_secrets);

    o = cJSON_AddObjectToObject(root, "weather");
    cJSON_AddNumberToObject(o, "lat", round((double)s->lat * 1e4) / 1e4);
    cJSON_AddNumberToObject(o, "lon", round((double)s->lon * 1e4) / 1e4);
    cJSON_AddStringToObject(o, "place", s->place);

    o = cJSON_AddObjectToObject(root, "mqtt");
    cJSON_AddBoolToObject(o, "enabled", s->mqtt.enabled);
    cJSON_AddStringToObject(o, "uri", s->mqtt.uri);
    cJSON_AddStringToObject(o, "user", s->mqtt.user);
    add_secret(o, "password", s->mqtt.password, with_secrets);
    cJSON_AddStringToObject(o, "base_topic", s->mqtt.base_topic);
    cJSON_AddStringToObject(o, "discovery_prefix", s->mqtt.discovery_prefix);

    cJSON *crew = cJSON_AddArrayToObject(root, "crew");
    for (int i = 0; i < s->crew_count; i++) {
        const crew_member_t *m = &s->crew[i];
        o = cJSON_CreateObject();
        cJSON_AddStringToObject(o, "host", m->host);
        cJSON_AddStringToObject(o, "name", m->name);
        cJSON_AddStringToObject(o, "dir", k_dir_tokens[m->dir]);
        cJSON_AddNumberToObject(o, "trim", m->trim);
        cJSON_AddBoolToObject(o, "enabled", m->enabled);
        cJSON_AddItemToArray(crew, o);
    }
    return root;
}

/* ------------------------------------------------------------------------ */
/* Storage                                                                  */
/* ------------------------------------------------------------------------ */

static void load(void)
{
    nvs_handle_t h;
    if (nvs_open(NVS_NAMESPACE, NVS_READONLY, &h) != ESP_OK) return;
    size_t len = 0;
    if (nvs_get_str(h, NVS_KEY, NULL, &len) == ESP_OK && len > 1) {
        char *json = malloc(len);
        if (json && nvs_get_str(h, NVS_KEY, json, &len) == ESP_OK) {
            cJSON *root = cJSON_Parse(json);
            char err[64] = "";
            /* Stored values were valid when written; an error here only
             * skips the rest of a document from an incompatible version. */
            if (!root || parse(root, &s_set, err, sizeof(err)) != ESP_OK) {
                ESP_LOGW(TAG, "Stored settings only partly usable (%s)", err);
            }
            cJSON_Delete(root);
        }
        free(json);
    }
    nvs_close(h);
}

static void save(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    cJSON *root = to_json(&s_set, true);
    s_dirty = false;
    xSemaphoreGive(s_lock);

    char *json = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    if (!json) return;

    nvs_handle_t h;
    esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READWRITE, &h);
    if (err == ESP_OK) {
        err = nvs_set_str(h, NVS_KEY, json);
        if (err == ESP_OK) err = nvs_commit(h);
        nvs_close(h);
    }
    if (err != ESP_OK) ESP_LOGE(TAG, "Saving failed: %s", esp_err_to_name(err));
    free(json);
}

static void mark_changed(void)
{
    s_rev++;
    s_dirty = true;
    s_dirty_since_ms = esp_timer_get_time() / 1000;
}

/* ------------------------------------------------------------------------ */
/* Public API                                                               */
/* ------------------------------------------------------------------------ */

void settings_init(void)
{
    s_lock = xSemaphoreCreateMutex();
    set_defaults(&s_set);
    load();
    s_boot = s_set;
    ESP_LOGI(TAG, "%s (%s), role %s", s_set.name, s_set.hostname, k_role_tokens[s_set.role]);
}

const settings_t *settings_lock(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    return &s_set;
}

void settings_unlock(void) { xSemaphoreGive(s_lock); }

uint32_t settings_rev(void) { return s_rev; }

esp_err_t settings_apply_json(const cJSON *root, char *err, size_t errlen)
{
    if (!cJSON_IsObject(root)) {
        snprintf(err, errlen, "expected a JSON object");
        return ESP_ERR_INVALID_ARG;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_work = s_set;
    esp_err_t r = parse(root, &s_work, err, errlen);
    if (r == ESP_OK && memcmp(&s_work, &s_set, sizeof(s_set)) != 0) {
        s_set = s_work;
        mark_changed();
    }
    xSemaphoreGive(s_lock);
    return r;
}

cJSON *settings_to_json(bool with_secrets)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    cJSON *o = to_json(&s_set, with_secrets);
    xSemaphoreGive(s_lock);
    return o;
}

void settings_set_mode(int mode)
{
    if (mode < MODE_OFF || mode > MODE_MANUAL) return;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_set.ctl.mode != mode) {
        s_set.ctl.mode = mode;
        mark_changed();
    }
    xSemaphoreGive(s_lock);
}

void settings_set_manual_speed(int percent)
{
    percent = percent < 0 ? 0 : percent > 100 ? 100 : percent;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_set.ctl.manual_speed != percent) {
        s_set.ctl.manual_speed = percent;
        mark_changed();
    }
    xSemaphoreGive(s_lock);
}

void settings_set_target_rh(float rh)
{
    if (isnan(rh)) return;
    rh = rh < 20 ? 20 : rh > 95 ? 95 : rh;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_set.ctl.target_rh != rh) {
        s_set.ctl.target_rh = rh;
        mark_changed();
    }
    xSemaphoreGive(s_lock);
}

bool settings_restart_required(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const bool r = s_set.role != s_boot.role ||
                   strcmp(s_set.hostname, s_boot.hostname) != 0 ||
                   strcmp(s_set.name, s_boot.name) != 0 ||          /* mDNS instance name */
                   strcmp(s_set.wifi_ssid, s_boot.wifi_ssid) != 0 ||
                   strcmp(s_set.wifi_password, s_boot.wifi_password) != 0 ||
                   strcmp(s_set.tz, s_boot.tz) != 0 ||
                   s_set.fan.pin_pwm != s_boot.fan.pin_pwm ||
                   s_set.fan.pin_tach != s_boot.fan.pin_tach ||
                   s_set.fan.pin_power != s_boot.fan.pin_power ||
                   s_set.fan.invert != s_boot.fan.invert;
    xSemaphoreGive(s_lock);
    return r;
}

void settings_tick(void)
{
    if (s_dirty && esp_timer_get_time() / 1000 - s_dirty_since_ms >= SAVE_DELAY_MS) save();
}

void settings_flush(void)
{
    if (s_dirty) save();
}

void settings_factory_reset(void)
{
    ESP_LOGW(TAG, "Factory reset");
    nvs_flash_erase();
    esp_restart();
}
