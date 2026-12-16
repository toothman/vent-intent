// SPDX-License-Identifier: MIT
/* The last 24 hours of climate values and fan speed, kept in RAM. */
#pragma once
#include "esp_http_server.h"
#include "climate.h"

void history_add(const climate_side_t *in, const climate_side_t *out, int speed);

/* Streams the history as JSON (chunked, no large allocation). */
esp_err_t history_send(httpd_req_t *req);
