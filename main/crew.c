// SPDX-License-Identifier: MIT
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_http_client.h"
#include "esp_netif.h"
#include "mdns.h"
#include "settings.h"
#include "wifi.h"
#include "control.h"
#include "crew.h"

static const char *TAG = "crew";

typedef struct {
    char host[48];              /* settings entry this state belongs to */
    char addr[48];              /* resolved address, or the host as is  */
    int64_t seen_s;             /* uptime of the last answer + 1        */
    crew_status_t st;
} member_state_t;

static member_state_t s_member[MAX_CREW];
static SemaphoreHandle_t s_lock;
static TaskHandle_t s_task;

static int64_t now_s(void) { return esp_timer_get_time() / 1000000; }

void crew_notify(void)
{
    if (s_task) xTaskNotifyGive(s_task);
}

/* "name.local" is resolved via mDNS, everything else by the HTTP client */
static bool resolve(const char *host, char *ip, size_t len)
{
    const size_t n = strlen(host);
    if (n > 6 && !strcasecmp(host + n - 6, ".local")) {
        char name[48];
        strlcpy(name, host, sizeof(name));
        name[n - 6] = '\0';
        esp_ip4_addr_t addr = { 0 };
        if (mdns_query_a(name, 1500, &addr) != ESP_OK) return false;
        snprintf(ip, len, IPSTR, IP2STR(&addr));
        return true;
    }
    strlcpy(ip, host, len);
    return true;
}

static bool send_command(member_state_t *m, int speed, const char *captain, crew_status_t *st)
{
    char url[128], body[96], resp[384];

    if (!m->addr[0] && !resolve(m->host, m->addr, sizeof(m->addr))) {
        strlcpy(st->error, "name not found", sizeof(st->error));
        return false;
    }
    snprintf(url, sizeof(url), "http://%s/api/crew/command", m->addr);
    const int len = snprintf(body, sizeof(body), "{\"speed\":%d,\"captain\":\"%s\"}", speed, captain);

    esp_http_client_config_t cfg = { .url = url, .method = HTTP_METHOD_POST,
                                     .timeout_ms = CREW_TIMEOUT_MS };
    esp_http_client_handle_t c = esp_http_client_init(&cfg);
    if (!c) return false;
    esp_http_client_set_header(c, "Content-Type", "application/json");

    int status = -1, n = 0;
    if (esp_http_client_open(c, len) == ESP_OK &&
        esp_http_client_write(c, body, len) == len &&
        esp_http_client_fetch_headers(c) >= 0) {
        status = esp_http_client_get_status_code(c);
        n = esp_http_client_read_response(c, resp, sizeof(resp) - 1);
    }
    esp_http_client_close(c);
    esp_http_client_cleanup(c);
    resp[n > 0 ? n : 0] = '\0';

    if (status < 0) {
        strlcpy(st->error, "not reachable", sizeof(st->error));
        m->addr[0] = '\0';                /* resolve again next time */
        return false;
    }
    cJSON *o = cJSON_Parse(resp);
    const cJSON *e = cJSON_GetObjectItem(o, "error");
    if (status != 200 || !o) {
        if (cJSON_IsString(e)) strlcpy(st->error, e->valuestring, sizeof(st->error));
        else snprintf(st->error, sizeof(st->error), "HTTP %d", status);
        cJSON_Delete(o);
        return false;
    }
    const cJSON *v;
    if (cJSON_IsNumber(v = cJSON_GetObjectItem(o, "speed"))) st->speed = v->valueint;
    if (cJSON_IsNumber(v = cJSON_GetObjectItem(o, "rpm"))) st->rpm = v->valueint;
    if (cJSON_IsNumber(v = cJSON_GetObjectItem(o, "rssi"))) st->rssi = v->valueint;
    st->running = cJSON_IsTrue(cJSON_GetObjectItem(o, "running"));
    if (cJSON_IsString(v = cJSON_GetObjectItem(o, "fw"))) strlcpy(st->fw, v->valuestring, sizeof(st->fw));
    if (cJSON_IsString(v = cJSON_GetObjectItem(o, "name"))) strlcpy(st->device, v->valuestring, sizeof(st->device));
    cJSON_Delete(o);
    st->error[0] = '\0';
    return true;
}

static void crew_task(void *arg)
{
    static crew_member_t list[MAX_CREW];
    char captain[32];

    while (true) {
        ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(CREW_INTERVAL_MS));

        const settings_t *s = settings_lock();
        const int count = s->role == ROLE_CAPTAIN ? s->crew_count : 0;
        memcpy(list, s->crew, sizeof(list));
        strlcpy(captain, s->hostname, sizeof(captain));
        settings_unlock();

        wifi_info_t net;
        wifi_get_info(&net);
        control_status_t ctl;
        control_get(&ctl);

        for (int i = 0; i < MAX_CREW; i++) {
            member_state_t *m = &s_member[i];
            if (i >= count || strcmp(m->host, list[i].host) != 0) {
                /* Slot is empty or now holds a different device */
                xSemaphoreTake(s_lock, portMAX_DELAY);
                memset(m, 0, sizeof(*m));
                if (i < count) strlcpy(m->host, list[i].host, sizeof(m->host));
                xSemaphoreGive(s_lock);
            }
            if (i >= count) continue;
            if (!list[i].enabled || !net.connected) {
                /* Not commanded right now: do not keep showing the last answer */
                xSemaphoreTake(s_lock, portMAX_DELAY);
                m->st.online = false;
                m->st.speed = m->st.rpm = 0;
                m->st.running = false;
                strlcpy(m->st.error, list[i].enabled ? "captain has no Wi-Fi" : "", sizeof(m->st.error));
                xSemaphoreGive(s_lock);
                continue;
            }

            int speed = ctl.target > 0 ? (ctl.target * list[i].trim + 50) / 100 : 0;
            if (ctl.target > 0 && speed < 1) speed = 1;

            crew_status_t st = m->st;
            const bool ok = send_command(m, speed, captain, &st);
            xSemaphoreTake(s_lock, portMAX_DELAY);
            if (ok && !m->st.online) ESP_LOGI(TAG, "%s is online", m->host);
            if (!ok && m->st.online) ESP_LOGW(TAG, "%s: %s", m->host, st.error);
            st.online = ok;
            if (ok) m->seen_s = now_s() + 1;
            strlcpy(st.ip, m->addr, sizeof(st.ip));
            m->st = st;
            xSemaphoreGive(s_lock);
        }
    }
}

void crew_start(void)
{
    s_lock = xSemaphoreCreateMutex();
    xTaskCreate(crew_task, "crew", 6144, NULL, 4, &s_task);
}

void crew_get(int index, crew_status_t *out)
{
    memset(out, 0, sizeof(*out));
    out->age_s = -1;
    if (index < 0 || index >= MAX_CREW) return;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    *out = s_member[index].st;
    out->age_s = s_member[index].seen_s ? (int)(now_s() + 1 - s_member[index].seen_s) : -1;
    xSemaphoreGive(s_lock);
}

int crew_online_count(void)
{
    int n = 0;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    for (int i = 0; i < MAX_CREW; i++) n += s_member[i].st.online;
    xSemaphoreGive(s_lock);
    return n;
}

cJSON *crew_discover(void)
{
    cJSON *list = cJSON_CreateArray();
    wifi_info_t net;
    wifi_get_info(&net);

    mdns_result_t *results = NULL;
    if (mdns_query_ptr("_ventintent", "_tcp", 2000, 16, &results) != ESP_OK) return list;
    for (mdns_result_t *r = results; r; r = r->next) {
        if (!r->hostname || !strcmp(r->hostname, net.hostname)) continue;
        char buf[64];
        cJSON *o = cJSON_CreateObject();
        snprintf(buf, sizeof(buf), "%s.local", r->hostname);
        cJSON_AddStringToObject(o, "host", buf);
        for (mdns_ip_addr_t *a = r->addr; a; a = a->next) {
            if (a->addr.type != ESP_IPADDR_TYPE_V4) continue;
            snprintf(buf, sizeof(buf), IPSTR, IP2STR(&a->addr.u_addr.ip4));
            cJSON_AddStringToObject(o, "ip", buf);
            break;
        }
        cJSON_AddStringToObject(o, "name", r->instance_name ? r->instance_name : r->hostname);
        for (size_t i = 0; i < r->txt_count; i++) {
            if (!r->txt[i].key || !r->txt[i].value) continue;
            if (!strcmp(r->txt[i].key, "role") || !strcmp(r->txt[i].key, "fw")) {
                cJSON_AddStringToObject(o, r->txt[i].key, r->txt[i].value);
            }
        }
        cJSON_AddItemToArray(list, o);
    }
    mdns_query_results_free(results);
    return list;
}
