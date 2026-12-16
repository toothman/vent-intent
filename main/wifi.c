// SPDX-License-Identifier: MIT
/*
 * Wi-Fi station with a fallback setup access point, mDNS and SNTP.
 */
#include <stdio.h>
#include <string.h>
#include <time.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_netif_sntp.h"
#include "esp_wifi.h"
#include "esp_mac.h"
#include "esp_timer.h"
#include "esp_app_desc.h"
#include "mdns.h"
#include "lwip/sockets.h"
#include "settings.h"
#include "wifi.h"

#define AP_AFTER_MS     30000   /* open the setup AP after this long offline */
#define AP_CLOSE_MS     60000   /* close it again this long after connecting */
#define SCAN_MAX        20

static const char *TAG = "wifi";

static esp_netif_t *s_sta;
static char s_ssid[33], s_hostname[32], s_ap_ssid[32];
static uint8_t s_mac[6];
static volatile bool s_connected, s_ap_active, s_scanning;
static volatile int64_t s_state_since_ms;       /* last connect / disconnect */

static int64_t now_ms(void) { return esp_timer_get_time() / 1000; }

/* Captive portal: while the setup access point is open, every DNS name
 * resolves to this device, so phones show the setup page by themselves. */
static void dns_task(void *arg)
{
    uint8_t buf[512];
    const int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_port = htons(53),
                                .sin_addr.s_addr = htonl(INADDR_ANY) };
    if (sock < 0 || bind(sock, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        ESP_LOGW(TAG, "Captive portal DNS not available");
        if (sock >= 0) close(sock);
        vTaskDelete(NULL);
    }
    while (true) {
        struct sockaddr_in from;
        socklen_t flen = sizeof(from);
        const int n = recvfrom(sock, buf, sizeof(buf) - 16, 0, (struct sockaddr *)&from, &flen);
        /* Only answer clients of the access point (192.168.4.x) */
        if (n < 12 || !s_ap_active || (ntohl(from.sin_addr.s_addr) >> 8) != 0xC0A804) continue;
        if ((buf[2] & 0x80) || buf[4] != 0 || buf[5] != 1) continue;   /* one question */
        int q = 12;
        while (q < n && buf[q]) q += buf[q] + 1;
        q += 5;                                 /* root label, type, class */
        if (q > n) continue;
        buf[2] = 0x81; buf[3] = 0x80;           /* response, recursion available */
        buf[6] = 0; buf[7] = 1;                 /* one answer */
        buf[8] = buf[9] = buf[10] = buf[11] = 0;
        static const uint8_t answer[16] = { 0xC0, 0x0C, 0, 1, 0, 1, 0, 0, 0, 30, 0, 4,
                                            192, 168, 4, 1 };
        memcpy(buf + q, answer, sizeof(answer));
        sendto(sock, buf, q + sizeof(answer), 0, (struct sockaddr *)&from, flen);
    }
}

static void set_ap(bool on)
{
    if (on == s_ap_active) return;
    if (esp_wifi_set_mode(on ? WIFI_MODE_APSTA : WIFI_MODE_STA) == ESP_OK) {
        s_ap_active = on;
        if (on) ESP_LOGW(TAG, "Setup access point '%s' open: http://192.168.4.1/", s_ap_ssid);
        else ESP_LOGI(TAG, "Setup access point '%s' closed", s_ap_ssid);
    }
}

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        if (s_ssid[0]) esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        if (s_connected) {
            ESP_LOGW(TAG, "Disconnected from '%s'", s_ssid);
            s_state_since_ms = now_ms();
        }
        s_connected = false;
        if (s_ssid[0] && !s_scanning) esp_wifi_connect();
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *ev = data;
        ESP_LOGI(TAG, "Connected, web UI: http://" IPSTR "/  (http://%s.local/)",
                 IP2STR(&ev->ip_info.ip), s_hostname);
        s_connected = true;
        s_state_since_ms = now_ms();
    }
}

/* Opens / closes the setup access point depending on the connection */
static void watchdog_cb(void *arg)
{
    if (!s_ssid[0]) return;                     /* AP stays open until configured */
    const int64_t since = now_ms() - s_state_since_ms;
    if (!s_connected && !s_ap_active && since > AP_AFTER_MS) set_ap(true);
    if (s_connected && s_ap_active && since > AP_CLOSE_MS) set_ap(false);
}

void wifi_start(void)
{
    char name[32], tz[48];
    int role;
    wifi_config_t sta = { 0 }, ap = { 0 };

    const settings_t *s = settings_lock();
    strlcpy(s_ssid, s->wifi_ssid, sizeof(s_ssid));
    strlcpy(s_hostname, s->hostname, sizeof(s_hostname));
    strlcpy(name, s->name, sizeof(name));
    strlcpy(tz, s->tz, sizeof(tz));
    strlcpy((char *)sta.sta.ssid, s->wifi_ssid, sizeof(sta.sta.ssid));
    strlcpy((char *)sta.sta.password, s->wifi_password, sizeof(sta.sta.password));
    role = s->role;
    settings_unlock();

    esp_read_mac(s_mac, ESP_MAC_WIFI_STA);
    snprintf(s_ap_ssid, sizeof(s_ap_ssid), "Vent-Intent-%02X%02X", s_mac[4], s_mac[5]);

    s_sta = esp_netif_create_default_wifi_sta();
    esp_netif_create_default_wifi_ap();
    esp_netif_set_hostname(s_sta, s_hostname);

    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_event, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_event, NULL));
    esp_wifi_set_storage(WIFI_STORAGE_RAM);

    strlcpy((char *)ap.ap.ssid, s_ap_ssid, sizeof(ap.ap.ssid));
    ap.ap.ssid_len = strlen(s_ap_ssid);
    ap.ap.channel = 1;
    ap.ap.max_connection = 4;
    ap.ap.authmode = WIFI_AUTH_OPEN;

    sta.sta.scan_method = WIFI_ALL_CHANNEL_SCAN;        /* strongest AP of a mesh */
    sta.sta.sort_method = WIFI_CONNECT_AP_BY_SIGNAL;

    s_ap_active = !s_ssid[0];
    ESP_ERROR_CHECK(esp_wifi_set_mode(s_ap_active ? WIFI_MODE_APSTA : WIFI_MODE_STA));
    if (s_ssid[0]) ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &sta));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_APSTA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP, &ap));
    ESP_ERROR_CHECK(esp_wifi_set_mode(s_ap_active ? WIFI_MODE_APSTA : WIFI_MODE_STA));
    s_state_since_ms = now_ms();
    ESP_ERROR_CHECK(esp_wifi_start());
    esp_wifi_set_ps(WIFI_PS_NONE);                      /* responsive web UI */

    if (s_ap_active) {
        ESP_LOGW(TAG, "No Wi-Fi configured. Join '%s' and open http://192.168.4.1/", s_ap_ssid);
    } else {
        ESP_LOGI(TAG, "Connecting to '%s'", s_ssid);
    }

    xTaskCreate(dns_task, "dns", 3072, NULL, 3, NULL);

    const esp_timer_create_args_t targs = { .callback = watchdog_cb, .name = "wifi_wd" };
    esp_timer_handle_t t;
    esp_timer_create(&targs, &t);
    esp_timer_start_periodic(t, 5 * 1000 * 1000);

    /* <hostname>.local, and a service the captain uses to find crew members */
    if (mdns_init() == ESP_OK) {
        mdns_hostname_set(s_hostname);
        mdns_instance_name_set(name);
        mdns_service_add(NULL, "_http", "_tcp", WEB_PORT, NULL, 0);
        mdns_txt_item_t txt[] = {
            { "role", k_role_tokens[role] },
            { "name", name },
            { "fw", esp_app_get_description()->version },
        };
        mdns_service_add(name, "_ventintent", "_tcp", WEB_PORT, txt, 3);
    }

    /* Wall clock for the quiet hours */
    setenv("TZ", tz, 1);
    tzset();
    esp_sntp_config_t sntp = ESP_NETIF_SNTP_DEFAULT_CONFIG(NTP_SERVER);
    esp_netif_sntp_init(&sntp);
}

void wifi_get_info(wifi_info_t *out)
{
    memset(out, 0, sizeof(*out));
    out->connected = s_connected;
    out->ap_active = s_ap_active;
    strlcpy(out->ssid, s_ssid, sizeof(out->ssid));
    strlcpy(out->hostname, s_hostname, sizeof(out->hostname));
    strlcpy(out->ap_ssid, s_ap_ssid, sizeof(out->ap_ssid));
    snprintf(out->mac, sizeof(out->mac), "%02x:%02x:%02x:%02x:%02x:%02x",
             s_mac[0], s_mac[1], s_mac[2], s_mac[3], s_mac[4], s_mac[5]);

    esp_netif_ip_info_t ip;
    wifi_ap_record_t ap;
    if (s_connected && esp_netif_get_ip_info(s_sta, &ip) == ESP_OK) {
        snprintf(out->ip, sizeof(out->ip), IPSTR, IP2STR(&ip.ip));
    }
    if (s_connected && esp_wifi_sta_get_ap_info(&ap) == ESP_OK) out->rssi = ap.rssi;
}

cJSON *wifi_scan(void)
{
    cJSON *list = cJSON_CreateArray();
    wifi_scan_config_t cfg = { 0 };

    /* A scan cannot run while the station keeps trying to connect */
    s_scanning = true;
    if (!s_connected) {
        esp_wifi_disconnect();
        vTaskDelay(pdMS_TO_TICKS(100));
    }
    esp_err_t err = esp_wifi_scan_start(&cfg, true);
    if (err == ESP_OK) {
        uint16_t n = SCAN_MAX;
        wifi_ap_record_t *recs = calloc(SCAN_MAX, sizeof(*recs));
        if (recs && esp_wifi_scan_get_ap_records(&n, recs) == ESP_OK) {
            for (int i = 0; i < n; i++) {
                if (!recs[i].ssid[0]) continue;
                bool dup = false;               /* mesh networks show up once */
                for (int j = 0; j < i && !dup; j++) {
                    dup = !strcmp((char *)recs[i].ssid, (char *)recs[j].ssid);
                }
                if (dup) continue;
                cJSON *o = cJSON_CreateObject();
                cJSON_AddStringToObject(o, "ssid", (char *)recs[i].ssid);
                cJSON_AddNumberToObject(o, "rssi", recs[i].rssi);
                cJSON_AddBoolToObject(o, "secure", recs[i].authmode != WIFI_AUTH_OPEN);
                cJSON_AddItemToArray(list, o);
            }
        }
        free(recs);
    } else {
        ESP_LOGW(TAG, "Scan failed: %s", esp_err_to_name(err));
    }
    s_scanning = false;
    if (!s_connected && s_ssid[0]) esp_wifi_connect();
    return list;
}
