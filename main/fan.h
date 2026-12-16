// SPDX-License-Identifier: MIT
#pragma once
#include <stdbool.h>

typedef struct {
    int  speed;         /* commanded, 0..100 %          */
    int  rpm;           /* measured, 0 without a tacho  */
    bool running;       /* spinning (tacho) or commanded on */
    bool has_tach;
    bool has_pwm;
} fan_status_t;

/* Sets up PWM, tacho and the optional power switch from the settings. */
void fan_init(void);

/* 0 switches the fan (and its supply) off. */
void fan_set(int percent);

void fan_get(fan_status_t *out);
