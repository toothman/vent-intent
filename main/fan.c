// SPDX-License-Identifier: MIT
/*
 * 4-pin PC fan: 25 kHz PWM (LEDC), tacho (pulse counter) and an optional
 * MOSFET that cuts the supply, because many fans keep turning at 0 % PWM.
 */
#include <string.h>
#include "esp_log.h"
#include "esp_timer.h"
#include "driver/gpio.h"
#include "driver/ledc.h"
#include "driver/pulse_cnt.h"
#include "settings.h"
#include "fan.h"

#define DUTY_BITS       LEDC_TIMER_10_BIT
#define DUTY_MAX        1023
#define RPM_PERIOD_MS   2000

static const char *TAG = "fan";

static fan_settings_t s_cfg;
static pcnt_unit_handle_t s_pcnt;
static bool s_pwm_ok;
static volatile int s_speed = -1, s_rpm;

static void rpm_cb(void *arg)
{
    static int last;
    int count = 0;
    pcnt_unit_get_count(s_pcnt, &count);
    pcnt_unit_clear_count(s_pcnt);
    const int rpm = count * (60000 / RPM_PERIOD_MS) / s_cfg.tach_ppr;
    s_rpm = (rpm + last) / 2;           /* average of two windows */
    last = rpm;
}

static void tach_init(void)
{
    pcnt_unit_config_t unit = { .high_limit = 30000, .low_limit = -1 };
    pcnt_chan_config_t chan = { .edge_gpio_num = s_cfg.pin_tach, .level_gpio_num = -1 };
    /* The PWM couples into the tacho line; ignore anything shorter than 10 us */
    pcnt_glitch_filter_config_t filter = { .max_glitch_ns = 10000 };
    pcnt_channel_handle_t ch;

    if (pcnt_new_unit(&unit, &s_pcnt) != ESP_OK ||
        pcnt_unit_set_glitch_filter(s_pcnt, &filter) != ESP_OK ||
        pcnt_new_channel(s_pcnt, &chan, &ch) != ESP_OK) {
        ESP_LOGE(TAG, "Cannot set up the tacho on GPIO %d", s_cfg.pin_tach);
        s_pcnt = NULL;
        return;
    }
    pcnt_channel_set_edge_action(ch, PCNT_CHANNEL_EDGE_ACTION_INCREASE,
                                 PCNT_CHANNEL_EDGE_ACTION_HOLD);
    /* Tacho is open collector. GPIO 34-39 have no internal pull-up. */
    gpio_set_pull_mode(s_cfg.pin_tach, GPIO_PULLUP_ONLY);
    pcnt_unit_enable(s_pcnt);
    pcnt_unit_clear_count(s_pcnt);
    pcnt_unit_start(s_pcnt);

    const esp_timer_create_args_t args = { .callback = rpm_cb, .name = "rpm" };
    esp_timer_handle_t t;
    esp_timer_create(&args, &t);
    esp_timer_start_periodic(t, RPM_PERIOD_MS * 1000);
}

void fan_init(void)
{
    const settings_t *s = settings_lock();
    s_cfg = s->fan;
    settings_unlock();

    if (s_cfg.pin_power >= 0) {
        gpio_reset_pin(s_cfg.pin_power);
        gpio_set_level(s_cfg.pin_power, 0);
        gpio_set_direction(s_cfg.pin_power, GPIO_MODE_OUTPUT);
    }
    if (s_cfg.pin_pwm >= 0) {
        const ledc_timer_config_t timer = {
            .speed_mode = LEDC_HIGH_SPEED_MODE, .duty_resolution = DUTY_BITS,
            .timer_num = LEDC_TIMER_0, .freq_hz = FAN_PWM_HZ, .clk_cfg = LEDC_AUTO_CLK,
        };
        const ledc_channel_config_t chan = {
            .gpio_num = s_cfg.pin_pwm, .speed_mode = LEDC_HIGH_SPEED_MODE,
            .channel = LEDC_CHANNEL_0, .timer_sel = LEDC_TIMER_0, .duty = 0,
            .flags.output_invert = s_cfg.invert,
        };
        s_pwm_ok = ledc_timer_config(&timer) == ESP_OK && ledc_channel_config(&chan) == ESP_OK;
        if (!s_pwm_ok) ESP_LOGE(TAG, "Cannot set up PWM on GPIO %d", s_cfg.pin_pwm);
    }
    if (s_cfg.pin_tach >= 0) tach_init();
    fan_set(0);
    ESP_LOGI(TAG, "PWM GPIO %d, tacho GPIO %d, power GPIO %d",
             s_cfg.pin_pwm, s_cfg.pin_tach, s_cfg.pin_power);
}

void fan_set(int percent)
{
    percent = percent < 0 ? 0 : percent > 100 ? 100 : percent;

    /* min_pwm and ppr can be tuned without a restart */
    const settings_t *s = settings_lock();
    const int min_pwm = s->fan.min_pwm;
    s_cfg.tach_ppr = s->fan.tach_ppr;
    settings_unlock();

    static int last_min = -1;
    if (percent == s_speed && min_pwm == last_min) return;
    s_speed = percent;
    last_min = min_pwm;

    if (s_pwm_ok) {
        /* 1..100 % maps to min_pwm..100 % duty */
        const int duty_pct_x10 = percent == 0 ? 0
                               : min_pwm * 10 + (1000 - min_pwm * 10) * percent / 100;
        ledc_set_duty(LEDC_HIGH_SPEED_MODE, LEDC_CHANNEL_0, DUTY_MAX * duty_pct_x10 / 1000);
        ledc_update_duty(LEDC_HIGH_SPEED_MODE, LEDC_CHANNEL_0);
    }
    if (s_cfg.pin_power >= 0) gpio_set_level(s_cfg.pin_power, percent > 0);
}

void fan_get(fan_status_t *out)
{
    out->speed = s_speed < 0 ? 0 : s_speed;
    out->has_tach = s_pcnt != NULL;
    out->has_pwm = s_pwm_ok;
    out->rpm = s_pcnt ? s_rpm : 0;
    out->running = s_pcnt ? s_rpm > 50 : out->speed > 0;
}
