// SPDX-License-Identifier: MIT
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_http_client.h"
#include "esp_crt_bundle.h"
#include "cJSON.h"
#include "settings.h"
#include "wifi.h"
#include "climate.h"

#define BODY_MAX    4096
#define RETRY_S     20          /* after a failed fetch */

static const char *TAG = "climate";

typedef struct {
    float  v[2];                /* VAL_TEMP, VAL_HUM            */
    int64_t at_s[2];            /* uptime of the value, 0 = none */
    char   error[64];
} side_state_t;

static side_state_t s_side[2];
static SemaphoreHandle_t s_lock;
static TaskHandle_t s_task;
static volatile bool s_refresh;

static int64_t now_s(void) { return esp_timer_get_time() / 1000000; }

/* ------------------------------------------------------------------------ */
/* Psychrometrics (Magnus formula)                                          */
/* ------------------------------------------------------------------------ */

#define MAGNUS_A 17.62f
#define MAGNUS_B 243.12f

float climate_dew_point(float t, float rh)
{
    if (rh < 1) rh = 1;
    const float g = logf(rh / 100.0f) + MAGNUS_A * t / (MAGNUS_B + t);
    return MAGNUS_B * g / (MAGNUS_A - g);
}

float climate_abs_humidity(float t, float rh)
{
    const float svp = 6.112f * expf(MAGNUS_A * t / (MAGNUS_B + t));    /* hPa */
    return 216.7f * (rh / 100.0f * svp) / (273.15f + t);
}

/* ------------------------------------------------------------------------ */
/* State                                                                    */
/* ------------------------------------------------------------------------ */

void climate_set(side_t side, value_kind_t kind, float value)
{
    if (isnan(value) || isinf(value)) return;
    if (kind == VAL_HUM && (value < 0 || value > 100)) return;
    if (kind == VAL_TEMP && (value < -60 || value > 80)) return;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_side[side].v[kind] = value;
    s_side[side].at_s[kind] = now_s() + 1;      /* never 0 */
    xSemaphoreGive(s_lock);
}

static void set_error(side_t side, const char *msg)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    strlcpy(s_side[side].error, msg, sizeof(s_side[side].error));
    xSemaphoreGive(s_lock);
    if (msg[0]) ESP_LOGW(TAG, "%s: %s", side == SIDE_IN ? "inside" : "outside", msg);
}

void climate_get(climate_side_t *inside, climate_side_t *outside)
{
    const settings_t *s = settings_lock();
    const int stale_s = s->ctl.stale_min * 60;
    const int src[2] = { s->inside.source, s->outside.source };
    settings_unlock();

    climate_side_t *out[2] = { inside, outside };
    const int64_t now = now_s() + 1;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    for (int i = 0; i < 2; i++) {
        const side_state_t *st = &s_side[i];
        climate_side_t *o = out[i];
        memset(o, 0, sizeof(*o));
        o->source = src[i];
        o->t = st->v[VAL_TEMP];
        o->rh = st->v[VAL_HUM];
        strlcpy(o->error, st->error, sizeof(o->error));
        if (!st->at_s[0] || !st->at_s[1] || src[i] == SRC_NONE) {
            o->age_s = -1;
            o->t = o->rh = o->dp = o->ah = NAN;
            continue;
        }
        const int64_t oldest = st->at_s[0] < st->at_s[1] ? st->at_s[0] : st->at_s[1];
        o->age_s = (int)(now - oldest);
        o->valid = o->age_s <= stale_s;
        o->dp = climate_dew_point(o->t, o->rh);
        o->ah = climate_abs_humidity(o->t, o->rh);
    }
    xSemaphoreGive(s_lock);
}

void climate_refresh(void)
{
    s_refresh = true;
    if (s_task) xTaskNotifyGive(s_task);
}

/* ------------------------------------------------------------------------ */
/* HTTP                                                                     */
/* ------------------------------------------------------------------------ */

/* GET into a NUL terminated buffer (truncated if larger). Returns the HTTP
 * status, or -1 if the server could not be reached.                        */
static int http_get(const char *url, const char *bearer, char *body, size_t len)
{
    esp_http_client_config_t cfg = {
        .url = url,
        .timeout_ms = 8000,
        .buffer_size = 1024,
        .buffer_size_tx = 1024,         /* room for the long HA token */
        .crt_bundle_attach = esp_crt_bundle_attach,
    };
    body[0] = '\0';
    esp_http_client_handle_t c = esp_http_client_init(&cfg);
    if (!c) return -1;

    int status = -1;
    if (bearer && bearer[0]) {
        char *auth = malloc(strlen(bearer) + 8);
        if (auth) {
            sprintf(auth, "Bearer %s", bearer);
            esp_http_client_set_header(c, "Authorization", auth);
            free(auth);
        }
    }
    esp_http_client_set_header(c, "Accept", "application/json");
    if (esp_http_client_open(c, 0) == ESP_OK && esp_http_client_fetch_headers(c) >= 0) {
        status = esp_http_client_get_status_code(c);
        int n = esp_http_client_read_response(c, body, len - 1);
        body[n > 0 ? n : 0] = '\0';
    }
    esp_http_client_close(c);
    esp_http_client_cleanup(c);
    return status;
}

/* ------------------------------------------------------------------------ */
/* Home Assistant: GET /api/states/<entity>                                 */
/* ------------------------------------------------------------------------ */

/* Finds "key": <number or "number"> after `from`. Works on truncated JSON. */
static bool json_number_after(const char *from, const char *key, float *out)
{
    char pat[72];
    snprintf(pat, sizeof(pat), "\"%s\"", key);
    const char *p = strstr(from, pat);
    if (!p) return false;
    p += strlen(pat);
    while (*p == ' ' || *p == ':') p++;
    if (*p == '"') p++;
    char *end;
    const float v = strtof(p, &end);
    if (end == p) return false;
    *out = v;
    return true;
}

/* ref is "sensor.keller_temperature" or "weather.home#temperature" */
static bool ha_fetch(const char *base, const char *token, const char *ref, char *body,
                     float *out, char *err, size_t errlen)
{
    char entity[96], url[224];
    strlcpy(entity, ref, sizeof(entity));
    char *attr = strchr(entity, '#');
    if (attr) *attr++ = '\0';
    if (!entity[0]) {
        snprintf(err, errlen, "no entity configured");
        return false;
    }
    snprintf(url, sizeof(url), "%s/api/states/%s", base, entity);

    const int status = http_get(url, token, body, BODY_MAX);
    if (status < 0) snprintf(err, errlen, "Home Assistant unreachable");
    else if (status == 401) snprintf(err, errlen, "Home Assistant rejects the token");
    else if (status == 404) snprintf(err, errlen, "%.48s not found", entity);
    else if (status != 200) snprintf(err, errlen, "Home Assistant: HTTP %d", status);
    if (status != 200) return false;

    bool ok;
    if (attr) {
        const char *attrs = strstr(body, "\"attributes\"");
        ok = attrs && json_number_after(attrs, attr, out);
    } else {
        ok = json_number_after(body, "state", out);
    }
    if (!ok) snprintf(err, errlen, "%.40s has no numeric value", ref);
    return ok;
}

static bool fetch_ha(side_t side, const side_settings_t *cfg, const char *base,
                     const char *token, char *body)
{
    char err[64] = "";
    float t, rh;
    if (!base[0] || !token[0]) {
        set_error(side, "Home Assistant URL or token missing");
        return false;
    }
    if (!ha_fetch(base, token, cfg->temp, body, &t, err, sizeof(err)) ||
        !ha_fetch(base, token, cfg->hum, body, &rh, err, sizeof(err))) {
        set_error(side, err);
        return false;
    }
    climate_set(side, VAL_TEMP, t);
    climate_set(side, VAL_HUM, rh);
    set_error(side, "");
    return true;
}

/* ------------------------------------------------------------------------ */
/* Open-Meteo (no API key)                                                  */
/* ------------------------------------------------------------------------ */

static bool fetch_weather(side_t side, float lat, float lon, char *body)
{
    char url[192];
    snprintf(url, sizeof(url),
             "https://api.open-meteo.com/v1/forecast?latitude=%.4f&longitude=%.4f"
             "&current=temperature_2m,relative_humidity_2m", (double)lat, (double)lon);

    const int status = http_get(url, NULL, body, BODY_MAX);
    if (status != 200) {
        char err[64];
        if (status < 0) snprintf(err, sizeof(err), "weather service unreachable");
        else snprintf(err, sizeof(err), "weather service: HTTP %d", status);
        set_error(side, err);
        return false;
    }
    float t, rh;
    const char *cur = strstr(body, "\"current\"");
    if (!cur || !json_number_after(cur, "temperature_2m", &t) ||
        !json_number_after(cur, "relative_humidity_2m", &rh)) {
        set_error(side, "unexpected answer from the weather service");
        return false;
    }
    climate_set(side, VAL_TEMP, t);
    climate_set(side, VAL_HUM, rh);
    set_error(side, "");
    return true;
}

/* ------------------------------------------------------------------------ */
/* Task                                                                     */
/* ------------------------------------------------------------------------ */

static void climate_task(void *arg)
{
    static settings_t cfg;              /* too large for the stack */
    char *body = malloc(BODY_MAX);
    int64_t next[2] = { 0, 0 };
    uint32_t rev = UINT32_MAX;

    while (true) {
        ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(1000));

        if (s_refresh || rev != settings_rev()) {
            const settings_t *s = settings_lock();
            const bool sources_changed =
                memcmp(&s->inside, &cfg.inside, sizeof(cfg.inside)) ||
                memcmp(&s->outside, &cfg.outside, sizeof(cfg.outside)) ||
                strcmp(s->ha_url, cfg.ha_url) || strcmp(s->ha_token, cfg.ha_token) ||
                s->lat != cfg.lat || s->lon != cfg.lon || s->role != cfg.role;
            cfg = *s;
            rev = settings_rev();
            settings_unlock();
            if (sources_changed || s_refresh) {
                if (sources_changed) {
                    /* Old values belong to another sensor */
                    xSemaphoreTake(s_lock, portMAX_DELAY);
                    memset(s_side, 0, sizeof(s_side));
                    xSemaphoreGive(s_lock);
                }
                next[0] = next[1] = 0;
            }
            s_refresh = false;
        }
        if (cfg.role != ROLE_CAPTAIN) continue;

        wifi_info_t net;
        wifi_get_info(&net);
        const side_settings_t *sides[2] = { &cfg.inside, &cfg.outside };
        for (int i = 0; i < 2; i++) {
            const int src = sides[i]->source;
            if (now_s() < next[i]) continue;
            if (src == SRC_NONE || src == SRC_MQTT) {
                /* MQTT values are pushed by the MQTT client */
                if (s_side[i].error[0]) set_error(i, "");
                next[i] = now_s() + 3600;
                continue;
            }
            if (!net.connected) {
                set_error(i, "no Wi-Fi connection");
                next[i] = now_s() + 5;
                continue;
            }
            bool ok;
            if (src == SRC_HA) ok = fetch_ha(i, sides[i], cfg.ha_url, cfg.ha_token, body);
            else ok = fetch_weather(i, cfg.lat, cfg.lon, body);
            next[i] = now_s() + (!ok ? RETRY_S : src == SRC_HA ? HA_POLL_S : WEATHER_POLL_S);
        }
    }
}

void climate_start(void)
{
    s_lock = xSemaphoreCreateMutex();
    xTaskCreate(climate_task, "climate", 9216, NULL, 4, &s_task);
}
