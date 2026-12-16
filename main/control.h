// SPDX-License-Identifier: MIT
/*
 * Decides how fast the fans run.
 *
 * Captain: off / manual / auto (dew point comparison) plus boost and quiet
 * hours; the result is applied to its own fan and sent to the crew.
 * Crew: obeys the captain and stops if the captain goes silent.
 */
#pragma once
#include <stdbool.h>

typedef enum {
    R_OFF, R_MANUAL, R_BOOST, R_VENT, R_NO_DATA, R_COLD_IN, R_COLD_OUT, R_DRY,
    R_HUMID_OUT, R_HOLD, R_QUIET, R_WAITING, R_FAILSAFE, R_REMOTE, R_TEST,
    R_COUNT
} reason_t;

extern const char *const k_reason_tokens[R_COUNT];

typedef struct {
    int      target;            /* speed the whole crew should run, %   */
    int      local;             /* speed of this device's fan, %        */
    reason_t reason;
    bool     quiet_now;         /* inside the quiet hours               */
    bool     time_valid;        /* wall clock is set                    */
    float    dp_diff;           /* inside - outside dew point, NAN if unknown */
    int      boost_left_s;
    int      test_left_s;
    /* crew role */
    int      cmd_age_s;         /* since the last command, -1 = never   */
    char     captain[32];       /* who sent it                          */
} control_status_t;

void control_start(void);
void control_get(control_status_t *out);

/* Captain: run at maximum speed for the configured time. */
void control_boost(bool on);

/* Runs this device's own fan at a fixed speed for a while (setup, wiring test). */
void control_test(int percent, int seconds);

/* Crew: speed command from the captain. */
void control_command(int percent, const char *captain);
