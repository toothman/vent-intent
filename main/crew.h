// SPDX-License-Identifier: MIT
/*
 * Captain side of the crew link: sends the target speed to every crew
 * member over HTTP (POST /api/crew/command) and keeps their answers.
 */
#pragma once
#include <stdbool.h>
#include "cJSON.h"

typedef struct {
    bool online;
    int  speed, rpm;
    bool running;
    int  rssi;
    int  age_s;         /* since the last answer, -1 = never */
    char ip[48];        /* address in use: IP, or the DNS name as entered */
    char fw[16];
    char device[32];    /* name the device gives itself      */
    char error[48];
} crew_status_t;

void crew_start(void);

/* Send the current target speed now instead of at the next interval. */
void crew_notify(void);

/* Status of the member at this index of the settings' crew list. */
void crew_get(int index, crew_status_t *out);
int  crew_online_count(void);

/* Finds Vent Intent devices in the network via mDNS (blocks ~2 s). */
cJSON *crew_discover(void);
