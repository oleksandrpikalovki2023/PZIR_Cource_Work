idf_component_register(SRCS "telemetry.c" "command.c"
                       INCLUDE_DIRS "."
                       REQUIRES mqtt
                       PRIV_REQUIRES esp_wifi esp_timer esp_adc esp_netif esp_driver_gpio wifi_manager acs712)