#include <stdio.h>
#include <string.h>
#include <time.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/event_groups.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_netif_sntp.h"
#include "mqtt_client.h"
#include "wifi_manager.h"
#include "acs712.h"
#include "telemetry.h"
#include "command.h"

/* ====== Підключення датчиків (ESP32) ====== */
#define ACS_ADC_UNIT          ADC_UNIT_1
#define ACS_COUNT             2
#define ACS_MEAS              0               /* вимірювальний датчик (струм через нього тече) */
#define ACS_REF               1               /* опорний датчик: через нього 0 А, дає лише нуль */
/* Дільники обох датчиків мають бути однаковими (резистори 1 %), бо нуль
 * віднімається між різними каналами АЦП. */
#define ACS_DIVIDER_RATIO     2.0f            /* 10к + 10к */

static const adc_channel_t ACS_CHANNELS[ACS_COUNT] = {
    ADC_CHANNEL_4,   /* GPIO32: вимірювальний */
    ADC_CHANNEL_5,   /* GPIO33: опорний */
};
static const char *const ACS_METRIC = "current_1";
/* ============================================= */

static const char *TAG = "telemetry";
#define MQTT_CONNECTED_BIT BIT0

static EventGroupHandle_t s_events;
static esp_mqtt_client_handle_t s_mqtt;

static char s_uri[96];
static char s_device_id[32];
static char s_topic[96];
static uint32_t s_period_ms;

/* ---------- MQTT ---------- */
static void mqtt_event_handler(void *args, esp_event_base_t base,
                               int32_t id, void *data)
{
    switch ((esp_mqtt_event_id_t)id) {
    case MQTT_EVENT_CONNECTED:
        ESP_LOGI(TAG, "MQTT connected");
        xEventGroupSetBits(s_events, MQTT_CONNECTED_BIT);
        command_subscribe(((esp_mqtt_event_handle_t)data)->client);
        break;
    case MQTT_EVENT_DATA: {
        esp_mqtt_event_handle_t e = (esp_mqtt_event_handle_t)data;
        command_handle(e->client, e->topic, e->topic_len, e->data, e->data_len);
        break;
    }
    case MQTT_EVENT_DISCONNECTED:
        ESP_LOGW(TAG, "MQTT disconnected");
        xEventGroupClearBits(s_events, MQTT_CONNECTED_BIT);
        break;
    default:
        break;
    }
}

/* ---------- Допоміжні ---------- */
static void make_uuid_v4(char *out, size_t len)
{
    uint32_t r0 = esp_random(), r1 = esp_random();
    uint32_t r2 = esp_random(), r3 = esp_random();
    r1 = (r1 & 0xFFFF0FFFu) | 0x00004000u;   /* версія 4 */
    r2 = (r2 & 0x3FFFFFFFu) | 0x80000000u;   /* варіант RFC 4122 */
    snprintf(out, len, "%08lx-%04lx-%04lx-%04lx-%04lx%08lx",
             (unsigned long)r0,
             (unsigned long)(r1 >> 16), (unsigned long)(r1 & 0xFFFF),
             (unsigned long)(r2 >> 16), (unsigned long)(r2 & 0xFFFF),
             (unsigned long)r3);
}

static bool iso_utc_now(char *out, size_t len)
{
    time_t now = time(NULL);
    if (now < 1700000000) return false;      /* час ще не синхронізований */
    struct tm tm;
    gmtime_r(&now, &tm);
    strftime(out, len, "%Y-%m-%dT%H:%M:%SZ", &tm);
    return true;
}

/* ---------- Таска ---------- */
static void telemetry_task(void *arg)
{
    char payload[256], uuid[40], ts[24];

    wifi_manager_wait_connected(portMAX_DELAY);

    esp_sntp_config_t sntp_cfg = ESP_NETIF_SNTP_DEFAULT_CONFIG("pool.ntp.org");
    esp_netif_sntp_init(&sntp_cfg);
    if (esp_netif_sntp_sync_wait(pdMS_TO_TICKS(15000)) != ESP_OK) {
        ESP_LOGW(TAG, "SNTP not synced yet, events will be skipped until it is");
    }

    adc_oneshot_unit_handle_t adc;
    adc_oneshot_unit_init_cfg_t unit_cfg = { .unit_id = ACS_ADC_UNIT };
    ESP_ERROR_CHECK(adc_oneshot_new_unit(&unit_cfg, &adc));

    acs712_handle_t sensors[ACS_COUNT];
    for (int i = 0; i < ACS_COUNT; i++) {
        acs712_config_t acs = {
            .adc = adc,
            .unit = ACS_ADC_UNIT,
            .channel = ACS_CHANNELS[i],
            .divider_ratio = ACS_DIVIDER_RATIO,
            .samples = 100, /* більше усереднення проти шуму АЦП */
            /* sens_v_per_a = 0 -> значення за замовчуванням */
        };
        ESP_ERROR_CHECK(acs712_new(&acs, &sensors[i]));
    }

    command_init(s_device_id);

    esp_mqtt_client_config_t cfg = { .broker.address.uri = s_uri };
    s_mqtt = esp_mqtt_client_init(&cfg);
    esp_mqtt_client_register_event(s_mqtt, ESP_EVENT_ANY_ID, mqtt_event_handler, NULL);
    esp_mqtt_client_start(s_mqtt);

    TickType_t last_wake = xTaskGetTickCount();

    while (1) {
        bool online = wifi_manager_is_connected() &&
                      (xEventGroupGetBits(s_events) & MQTT_CONNECTED_BIT);
        if (!online) {
            ESP_LOGW(TAG, "No WiFi/MQTT, skipping cycle");
        } else if (!iso_utc_now(ts, sizeof(ts))) {
            ESP_LOGW(TAG, "Time not synced, skipping cycle");
        } else {
            float amps = 0;
            /* Нуль береться лише з опорного датчика */
            esp_err_t err = acs712_read_current_ref(sensors[ACS_MEAS], sensors[ACS_REF], &amps);
            if (err != ESP_OK) {
                ESP_LOGW(TAG, "%s: read failed (%s), event not published",
                         ACS_METRIC, esp_err_to_name(err));
            } else {
                make_uuid_v4(uuid, sizeof(uuid));
                int len = snprintf(payload, sizeof(payload),
                    "{\"schema_version\":1,"
                    "\"event_id\":\"%s\","
                    "\"device_id\":\"%s\","
                    "\"observed_at\":\"%s\","
                    "\"metric\":\"%s\","
                    "\"value\":%.3f,"
                    "\"unit\":\"A\","
                    "\"source\":\"sensor\"}",
                    uuid, s_device_id, ts, ACS_METRIC, amps);

                int id = esp_mqtt_client_publish(s_mqtt, s_topic, payload, len, 1, 0);
                if (id < 0) {
                    ESP_LOGW(TAG, "Publish failed: %s", payload);
                } else {
                    ESP_LOGI(TAG, "Published (id=%d): %s", id, payload);
                }
            }
        }
        vTaskDelayUntil(&last_wake, pdMS_TO_TICKS(s_period_ms));
    }
}

void telemetry_start(const char *broker_uri, const char *device_id, uint32_t period_ms)
{
    strlcpy(s_uri, broker_uri, sizeof(s_uri));
    strlcpy(s_device_id, device_id, sizeof(s_device_id));
    snprintf(s_topic, sizeof(s_topic), "pzir/course/%s/telemetry", s_device_id);
    s_period_ms = period_ms;
    s_events = xEventGroupCreate();
    xTaskCreate(telemetry_task, "telemetry", 6144, NULL, 5, NULL);
}