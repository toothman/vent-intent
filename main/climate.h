// SPDX-License-Identifier: MIT
/*
 * Inside and outside temperature / humidity from Home Assistant, a weather
 * API (Open-Meteo) or MQTT topics, plus the dew point maths.
 */
#pragma once
#include <stdbool.h>

typedef enum { SIDE_IN, SIDE_OUT } side_t;
typedef enum { VAL_TEMP, VAL_HUM } value_kind_t;

typedef struct {
    bool  valid;        /* temperature and humidity are both fresh */
    float t, rh;        /* degC, %                                  */
    float dp;           /* dew point, degC                          */
    float ah;           /* absolute humidity, g/m3                  */
    int   age_s;        /* age of the older of the two values, -1 = never */
    int   source;       /* source_t                                 */
    char  error[64];    /* last fetch problem, "" if fine           */
} climate_side_t;

float climate_dew_point(float t, float rh);
float climate_abs_humidity(float t, float rh);

void climate_start(void);
void climate_get(climate_side_t *inside, climate_side_t *outside);

/* Value received on an MQTT topic (called by the MQTT client). */
void climate_set(side_t side, value_kind_t kind, float value);

/* Fetch again right now (e.g. after a settings change). */
void climate_refresh(void);
