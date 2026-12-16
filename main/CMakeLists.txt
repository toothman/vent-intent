idf_component_register(
    SRCS "main.c" "settings.c" "wifi.c" "fan.c" "climate.c" "control.c"
         "crew.c" "history.c" "web_server.c" "mqtt_ha.c"
    INCLUDE_DIRS "."
    REQUIRES esp_driver_ledc esp_driver_pcnt esp_driver_gpio esp_wifi esp_netif
             esp_event esp_timer nvs_flash mqtt lwip esp_http_server
             esp_http_client esp-tls mbedtls json app_update esp_app_format
    EMBED_FILES "www/index.html.gz" "www/app.js.gz" "www/app.css.gz" "www/vue.js.gz"
)
