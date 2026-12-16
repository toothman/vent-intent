// SPDX-License-Identifier: MIT
/*
 * Vent Intent
 *
 * Dries a cellar by ventilating only when it helps: a captain compares the
 * dew point inside and outside and runs any number of fans, its own and
 * those of crew devices in the network. Every device runs this firmware;
 * the role is a setting. Configuration and live view in the web UI,
 * optional MQTT with Home Assistant discovery.
 */
#include <stdio.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_app_desc.h"
#include "esp_ota_ops.h"
#include "nvs_flash.h"
#include "settings.h"
#include "wifi.h"
#include "fan.h"
#include "climate.h"
#include "control.h"
#include "crew.h"
#include "web_server.h"
#include "mqtt_ha.h"

#define CONFIRM_AFTER_MS 30000

static const char *TAG = "main";

/* After an OTA update the new firmware has to prove itself: if it survives
 * the first 30 seconds with all services running it is marked valid,
 * otherwise the bootloader rolls back to the previous version.           */
static void confirm_firmware(void)
{
    esp_ota_img_states_t state;
    const esp_partition_t *running = esp_ota_get_running_partition();
    if (esp_ota_get_state_partition(running, &state) != ESP_OK ||
        state != ESP_OTA_IMG_PENDING_VERIFY) {
        return;
    }
    vTaskDelay(pdMS_TO_TICKS(CONFIRM_AFTER_MS));
    esp_ota_mark_app_valid_cancel_rollback();
    ESP_LOGI(TAG, "New firmware confirmed");
}

void app_main(void)
{
    ESP_LOGI(TAG, "Vent Intent %s", esp_app_get_description()->version);

    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ESP_ERROR_CHECK(nvs_flash_init());
    }
    settings_init();
    fan_init();                 /* fan off before anything else */

    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    wifi_start();

    climate_start();
    crew_start();
    control_start();
    web_server_start();
    mqtt_ha_start();

    confirm_firmware();
}
