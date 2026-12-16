// SPDX-License-Identifier: MIT
#include <stdio.h>
#include <string.h>
#include <math.h>
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "esp_timer.h"
#include "config.h"
#include "history.h"

#define NONE INT16_MIN

enum { H_T_IN, H_RH_IN, H_DP_IN, H_T_OUT, H_RH_OUT, H_DP_OUT, H_SPEED, H_SERIES };
static const char *const k_names[H_SERIES] = {
    "t_in", "rh_in", "dp_in", "t_out", "rh_out", "dp_out", "speed",
};

static int16_t s_data[HISTORY_POINTS][H_SERIES];    /* value x 10 */
static int s_head, s_count;
static int64_t s_last_s;
static SemaphoreHandle_t s_lock;

static int16_t enc(float v) { return isnan(v) ? NONE : (int16_t)lroundf(v * 10); }

void history_add(const climate_side_t *in, const climate_side_t *out, int speed)
{
    if (!s_lock) s_lock = xSemaphoreCreateMutex();
    xSemaphoreTake(s_lock, portMAX_DELAY);
    int16_t *p = s_data[s_head];
    p[H_T_IN] = in->valid ? enc(in->t) : NONE;
    p[H_RH_IN] = in->valid ? enc(in->rh) : NONE;
    p[H_DP_IN] = in->valid ? enc(in->dp) : NONE;
    p[H_T_OUT] = out->valid ? enc(out->t) : NONE;
    p[H_RH_OUT] = out->valid ? enc(out->rh) : NONE;
    p[H_DP_OUT] = out->valid ? enc(out->dp) : NONE;
    p[H_SPEED] = (int16_t)(speed * 10);
    s_head = (s_head + 1) % HISTORY_POINTS;
    if (s_count < HISTORY_POINTS) s_count++;
    s_last_s = esp_timer_get_time() / 1000000;
    xSemaphoreGive(s_lock);
}

esp_err_t history_send(httpd_req_t *req)
{
    char buf[HISTORY_POINTS * 7 + 64];
    if (!s_lock) s_lock = xSemaphoreCreateMutex();

    httpd_resp_set_type(req, "application/json");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");

    xSemaphoreTake(s_lock, portMAX_DELAY);
    const int count = s_count, first = (s_head - s_count + HISTORY_POINTS) % HISTORY_POINTS;
    const int age = s_count ? (int)(esp_timer_get_time() / 1000000 - s_last_s) : 0;
    xSemaphoreGive(s_lock);

    int n = snprintf(buf, sizeof(buf), "{\"interval_s\":%d,\"age_s\":%d,\"count\":%d",
                     HISTORY_INTERVAL_S, age, count);
    esp_err_t err = httpd_resp_send_chunk(req, buf, n);

    for (int k = 0; k < H_SERIES && err == ESP_OK; k++) {
        n = snprintf(buf, sizeof(buf), ",\"%s\":[", k_names[k]);
        xSemaphoreTake(s_lock, portMAX_DELAY);
        for (int i = 0; i < count; i++) {
            const int16_t v = s_data[(first + i) % HISTORY_POINTS][k];
            if (i) buf[n++] = ',';
            if (v == NONE) n += snprintf(buf + n, sizeof(buf) - n, "null");
            else if (k == H_SPEED) n += snprintf(buf + n, sizeof(buf) - n, "%d", v / 10);
            else n += snprintf(buf + n, sizeof(buf) - n, "%s%d.%d", v < 0 ? "-" : "",
                               abs(v) / 10, abs(v) % 10);
        }
        xSemaphoreGive(s_lock);
        buf[n++] = ']';
        err = httpd_resp_send_chunk(req, buf, n);
    }
    if (err == ESP_OK) err = httpd_resp_send_chunk(req, "}", 1);
    if (err == ESP_OK) err = httpd_resp_send_chunk(req, NULL, 0);
    return err;
}
