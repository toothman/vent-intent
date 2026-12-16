// SPDX-License-Identifier: MIT
/*
 * Runtime settings: one struct, stored as a JSON document in NVS. The same
 * JSON layout is used by the web API (GET/PATCH /api/settings).
 */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include "esp_err.h"
#include "cJSON.h"
#include "config.h"

typedef enum { ROLE_CAPTAIN, ROLE_CREW } role_t;
typedef enum { MODE_OFF, MODE_AUTO, MODE_MANUAL } ctl_mode_t;
typedef enum { SRC_NONE, SRC_HA, SRC_MQTT, SRC_WEATHER } source_t;
typedef enum { DIR_IN, DIR_OUT } fan_dir_t;

typedef struct {
    int  pin_pwm, pin_tach, pin_power;  /* -1 = not connected               */
    int  tach_ppr;                      /* tacho pulses per revolution      */
    int  min_pwm;                       /* duty (%) at speed 1 %            */
    bool invert;                        /* PWM signal is inverted           */
    int  dir;                           /* fan_dir_t, shown in the UI       */
    int  trim;                          /* % of the commanded speed (captain's own fan) */
    int  failsafe_s;                    /* crew: stop without captain, 0 = keep running */
} fan_settings_t;

typedef struct {
    int   mode;                         /* ctl_mode_t                       */
    int   manual_speed;                 /* %                                */
    float target_rh;                    /* ventilate while inside RH is above */
    float rh_hyst;
    float dp_on, dp_off, dp_full;       /* dew point difference inside - outside (K) */
    float min_temp_in, min_temp_out;    /* never cool the room below / frost guard   */
    int   speed_min, speed_max;         /* % at dp_on / dp_full             */
    int   boost_min;                    /* boost duration, minutes          */
    int   stale_min;                    /* sensor values older than this are invalid */
    bool  quiet;
    int   quiet_from, quiet_to;         /* minutes since midnight           */
    int   quiet_max;                    /* max speed during quiet hours, 0 = off */
} control_settings_t;

typedef struct {
    int  source;                        /* source_t                         */
    char temp[96];                      /* HA entity (opt. "#attribute") or MQTT topic */
    char hum[96];
} side_settings_t;

typedef struct {
    bool enabled;
    char uri[96];
    char user[32];
    char password[64];
    char base_topic[40];
    char discovery_prefix[32];
} mqtt_settings_t;

typedef struct {
    char host[48];                      /* IP or name.local                 */
    char name[32];
    int  dir;                           /* fan_dir_t                        */
    int  trim;                          /* % of the commanded speed         */
    bool enabled;
} crew_member_t;

typedef struct {
    char name[32];
    char hostname[32];
    int  role;                          /* role_t                           */
    char tz[48];                        /* POSIX TZ string                  */

    char wifi_ssid[33];
    char wifi_password[65];

    fan_settings_t     fan;
    control_settings_t ctl;
    side_settings_t    inside, outside;

    char  ha_url[96];
    char  ha_token[256];
    float lat, lon;
    char  place[48];

    mqtt_settings_t mqtt;

    int           crew_count;
    crew_member_t crew[MAX_CREW];
} settings_t;

extern const char *const k_role_tokens[2];
extern const char *const k_mode_tokens[3];
extern const char *const k_source_tokens[4];
extern const char *const k_dir_tokens[2];

/* Loads settings from NVS (or defaults). Call once after nvs_flash_init(). */
void settings_init(void);

/* Pointer to the live settings, valid until settings_unlock(). Keep the
 * lock short; copy what you need.                                         */
const settings_t *settings_lock(void);
void settings_unlock(void);

/* Monotonic counter, incremented on every change. */
uint32_t settings_rev(void);

/* Applies a (partial) JSON document in the layout of settings_to_json().
 * Numbers are clamped; nothing is stored if a value is invalid.            */
esp_err_t settings_apply_json(const cJSON *root, char *err, size_t errlen);

/* Secrets are replaced by "" plus "<key>_set": bool unless with_secrets.   */
cJSON *settings_to_json(bool with_secrets);

/* Shortcuts for MQTT / control */
void settings_set_mode(int mode);
void settings_set_manual_speed(int percent);
void settings_set_target_rh(float rh);

/* True if a setting that only applies after a restart was changed. */
bool settings_restart_required(void);

/* Writes pending changes to flash (debounced); call about once a second. */
void settings_tick(void);
void settings_flush(void);

/* Erases all settings and restarts. */
void settings_factory_reset(void);
