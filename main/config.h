// SPDX-License-Identifier: MIT
/*
 * Build-time configuration. Everything a user normally wants to change
 * (pins, role, sources, thresholds) is a runtime setting in the web UI;
 * the values here are only the defaults of a freshly flashed device.
 */
#pragma once

/* Default wiring, same as the ESPHome prototype (4-pin PC fan) */
#define DEFAULT_PIN_PWM     25      /* PWM to the fan, 25 kHz              */
#define DEFAULT_PIN_TACH    27      /* tacho from the fan (open collector) */
#define DEFAULT_PIN_POWER   (-1)    /* MOSFET that cuts the supply, -1 = none */

#define FAN_PWM_HZ          25000
#define MAX_CREW            8       /* crew members a captain can command  */
#define WEB_PORT            80

/* Captain -> crew */
#define CREW_INTERVAL_MS    5000    /* how often every member gets its speed */
#define CREW_TIMEOUT_MS     2000

/* Climate sources */
#define HA_POLL_S           60
#define WEATHER_POLL_S      600     /* Open-Meteo updates every 15 min     */

/* Auto mode never toggles on/off faster than this */
#define AUTO_MIN_HOLD_S     180

/* History kept in RAM: 288 x 5 min = 24 h */
#define HISTORY_POINTS      288
#define HISTORY_INTERVAL_S  300

#define NTP_SERVER          "pool.ntp.org"
