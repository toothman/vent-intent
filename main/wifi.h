// SPDX-License-Identifier: MIT
#pragma once
#include <stdbool.h>
#include "cJSON.h"

typedef struct {
    bool connected;
    bool ap_active;         /* setup access point is up */
    int  rssi;
    char ssid[33];
    char ip[16];
    char mac[18];
    char hostname[32];
    char ap_ssid[32];
} wifi_info_t;

/* Connects to the configured network. Without credentials, or if the
 * network stays unreachable, a setup access point is opened
 * (http://192.168.4.1).                                                  */
void wifi_start(void);

void wifi_get_info(wifi_info_t *out);

/* Blocking scan (2-3 s); returns an array of {ssid, rssi, secure}. */
cJSON *wifi_scan(void);
