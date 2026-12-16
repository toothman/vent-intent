// SPDX-License-Identifier: MIT
#pragma once
#include <stdbool.h>
#include <stddef.h>

/* Starts the MQTT task. Connects when MQTT is enabled in the settings and
 * follows setting changes at runtime.                                     */
void mqtt_ha_start(void);

void mqtt_ha_get_status(bool *enabled, bool *connected, char *error, size_t errlen);
