#include "nvs_flash.h"
#include "wifi_manager.h"
#include "telemetry.h"
#include "sdkconfig.h"

#define DEVICE_ID        CONFIG_APP_DEVICE_ID
#define WIFI_SSID        CONFIG_APP_WIFI_SSID
#define WIFI_PASS        CONFIG_APP_WIFI_PASS
#define MQTT_BROKER_URI  CONFIG_APP_MQTT_BROKER_URI
#define TELEMETRY_MS     CONFIG_APP_TELEMETRY_MS


void app_main(void)
{
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);

    wifi_manager_init(WIFI_SSID, WIFI_PASS);
    telemetry_start(MQTT_BROKER_URI, DEVICE_ID, TELEMETRY_MS);
}