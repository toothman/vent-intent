// SPDX-License-Identifier: MIT
#include <stdio.h>
#include <string.h>
#include <math.h>
#include <time.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "settings.h"
#include "climate.h"
#include "fan.h"
#include "crew.h"
#include "history.h"
#include "control.h"

static const char *TAG = "control";

const char *const k_reason_tokens[R_COUNT] = {
    "off", "manual", "boost", "vent", "no_data", "cold_in", "cold_out", "dry",
    "humid_out", "hold", "quiet", "waiting", "failsafe", "remote", "test",
};

static SemaphoreHandle_t s_lock;
static TaskHandle_t s_task;
static control_status_t s_status = { .cmd_age_s = -1, .dp_diff = NAN };

/* Guarded by s_lock */
static int64_t s_boost_until, s_test_until;
static int s_test_speed;
static int s_cmd_speed;
static int64_t s_cmd_at;                /* uptime (s) + 1, 0 = never */
static char s_cmd_from[32];

/* Auto mode state (control task only) */
static bool s_auto_on;
static int64_t s_auto_changed;          /* 0 = never */

static int64_t now_s(void) { return esp_timer_get_time() / 1000000; }

static bool quiet_now(const control_settings_t *c, bool *time_valid)
{
    time_t t = time(NULL);
    struct tm tm;
    localtime_r(&t, &tm);
    *time_valid = tm.tm_year > 120;     /* SNTP has set the clock */
    if (!c->quiet || !*time_valid || c->quiet_from == c->quiet_to) return false;
    const int m = tm.tm_hour * 60 + tm.tm_min;
    return c->quiet_from < c->quiet_to ? (m >= c->quiet_from && m < c->quiet_to)
                                       : (m >= c->quiet_from || m < c->quiet_to);
}

/* Should the room be ventilated right now, and how hard? */
static reason_t evaluate(const control_settings_t *c, const climate_side_t *in,
                         const climate_side_t *out, int *speed)
{
    *speed = 0;
    if (!in->valid || !out->valid) return R_NO_DATA;
    if (in->t < c->min_temp_in) return R_COLD_IN;
    if (out->t < c->min_temp_out) return R_COLD_OUT;
    if (in->rh < c->target_rh - (s_auto_on ? c->rh_hyst : 0)) return R_DRY;

    const float diff = in->dp - out->dp;
    if (diff < (s_auto_on ? c->dp_off : c->dp_on)) return R_HUMID_OUT;

    /* The drier the outside air, the faster */
    float k = c->dp_full > c->dp_on ? (diff - c->dp_on) / (c->dp_full - c->dp_on) : 1;
    k = k < 0 ? 0 : k > 1 ? 1 : k;
    *speed = (int)lroundf(c->speed_min + k * (c->speed_max - c->speed_min));
    return R_VENT;
}

static void captain_decide(const settings_t *s, control_status_t *st)
{
    const control_settings_t *c = &s->ctl;
    const int64_t now = now_s();
    climate_side_t in, out;
    climate_get(&in, &out);

    st->dp_diff = in.valid && out.valid ? in.dp - out.dp : NAN;
    st->quiet_now = quiet_now(c, &st->time_valid);
    st->boost_left_s = s_boost_until > now ? (int)(s_boost_until - now) : 0;

    if (st->boost_left_s > 0) {
        st->target = c->speed_max;
        st->reason = R_BOOST;
        return;
    }
    if (c->mode == MODE_OFF) {
        st->target = 0;
        st->reason = R_OFF;
        return;
    }
    if (c->mode == MODE_MANUAL) {
        st->target = c->manual_speed;
        st->reason = R_MANUAL;
        return;
    }

    int speed;
    reason_t r = evaluate(c, &in, &out, &speed);
    bool want = r == R_VENT;

    /* Do not toggle faster than AUTO_MIN_HOLD_S (missing data stops at once) */
    const bool held = s_auto_changed && now - s_auto_changed < AUTO_MIN_HOLD_S;
    if (want != s_auto_on && held && r != R_NO_DATA) {
        if (s_auto_on) {
            speed = c->speed_min;
            r = R_VENT;
        } else {
            speed = 0;
            r = R_HOLD;
        }
        want = s_auto_on;
    }
    if (want != s_auto_on) {
        s_auto_on = want;
        s_auto_changed = now + 1;
        ESP_LOGI(TAG, "Auto: %s (%s)", want ? "ventilating" : "paused", k_reason_tokens[r]);
    }
    if (want && st->quiet_now && speed > c->quiet_max) {
        speed = c->quiet_max;
        if (speed == 0) r = R_QUIET;
    }
    st->target = speed;
    st->reason = r;
}

static void crew_decide(const settings_t *s, control_status_t *st)
{
    st->dp_diff = NAN;
    st->boost_left_s = 0;
    quiet_now(&s->ctl, &st->time_valid);        /* only reports whether the clock is set */
    st->quiet_now = false;
    strlcpy(st->captain, s_cmd_from, sizeof(st->captain));
    if (!s_cmd_at) {
        st->cmd_age_s = -1;
        st->target = 0;
        st->reason = R_WAITING;
        return;
    }
    st->cmd_age_s = (int)(now_s() + 1 - s_cmd_at);
    if (s->fan.failsafe_s > 0 && st->cmd_age_s > s->fan.failsafe_s) {
        st->target = 0;
        st->reason = R_FAILSAFE;
    } else {
        st->target = s_cmd_speed;
        st->reason = R_REMOTE;
    }
}

static void control_task(void *arg)
{
    static settings_t cfg;
    int last_target = -1;
    int64_t next_sample = 15;

    while (true) {
        ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(1000));
        settings_tick();

        const settings_t *s = settings_lock();
        cfg = *s;
        settings_unlock();

        xSemaphoreTake(s_lock, portMAX_DELAY);
        control_status_t st = s_status;
        const int64_t now = now_s();
        if (cfg.role == ROLE_CAPTAIN) {
            captain_decide(&cfg, &st);
            st.cmd_age_s = -1;
            st.captain[0] = '\0';
            st.local = st.target > 0 ? (st.target * cfg.fan.trim + 50) / 100 : 0;
            if (st.target > 0 && st.local < 1) st.local = 1;
        } else {
            crew_decide(&cfg, &st);
            st.local = st.target;
        }
        st.test_left_s = s_test_until > now ? (int)(s_test_until - now) : 0;
        if (st.test_left_s > 0) {
            st.local = s_test_speed;
            /* A captain keeps reporting why the crew runs; a crew device
             * has only this one fan.                                     */
            if (cfg.role == ROLE_CREW) st.reason = R_TEST;
        }
        s_status = st;
        xSemaphoreGive(s_lock);

        fan_set(st.local);

        if (cfg.role == ROLE_CAPTAIN) {
            if (st.target != last_target) crew_notify();
            if (now >= next_sample) {
                next_sample = now + HISTORY_INTERVAL_S;
                climate_side_t in, out;
                climate_get(&in, &out);
                history_add(&in, &out, st.target);
            }
        }
        last_target = st.target;
    }
}

void control_start(void)
{
    s_lock = xSemaphoreCreateMutex();
    xTaskCreate(control_task, "control", 6144, NULL, 6, &s_task);
}

void control_get(control_status_t *out)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    *out = s_status;
    xSemaphoreGive(s_lock);
}

void control_boost(bool on)
{
    const settings_t *s = settings_lock();
    const int minutes = s->ctl.boost_min;
    settings_unlock();
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_boost_until = on ? now_s() + minutes * 60 : 0;
    xSemaphoreGive(s_lock);
    xTaskNotifyGive(s_task);
}

void control_test(int percent, int seconds)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_test_speed = percent < 0 ? 0 : percent > 100 ? 100 : percent;
    s_test_until = seconds > 0 ? now_s() + (seconds > 600 ? 600 : seconds) : 0;
    xSemaphoreGive(s_lock);
    xTaskNotifyGive(s_task);
}

void control_command(int percent, const char *captain)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_cmd_speed = percent < 0 ? 0 : percent > 100 ? 100 : percent;
    s_cmd_at = now_s() + 1;
    strlcpy(s_cmd_from, captain ? captain : "", sizeof(s_cmd_from));
    xSemaphoreGive(s_lock);
    xTaskNotifyGive(s_task);
}
