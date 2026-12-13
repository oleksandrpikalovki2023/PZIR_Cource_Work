#include <stdio.h>
#include <string.h>
#include <time.h>
#include <stdbool.h>
#include "driver/gpio.h"
#include "esp_log.h"
#include "command.h"

#define LED_GPIO      GPIO_NUM_2   /* пін D2 на платі */
#define HISTORY_SIZE  8
#define ID_LEN        40

static const char *TAG = "command";

static char s_device_id[32];
static char s_cmd_topic[96];
static char s_ack_topic[96];

/* Останні команди: повторний command_id не виконується вдруге. */
static struct {
    char id[ID_LEN];
    bool applied;
    char ack_at[24];
} s_history[HISTORY_SIZE];
static int s_next;

/* Значення рядкового поля з плаского JSON-об'єкта (без escape-послідовностей). */
static bool json_str(const char *json, const char *key, char *out, size_t len)
{
    char pattern[32];
    snprintf(pattern, sizeof(pattern), "\"%s\"", key);
    const char *p = strstr(json, pattern);
    if (!p) return false;
    p += strlen(pattern);
    while (*p == ' ') p++;
    if (*p++ != ':') return false;
    while (*p == ' ') p++;
    if (*p++ != '"') return false;
    const char *end = strchr(p, '"');
    if (!end || end == p || (size_t)(end - p) >= len) return false;
    memcpy(out, p, end - p);
    out[end - p] = '\0';
    return true;
}

static void send_ack(esp_mqtt_client_handle_t client, const char *id,
                     bool applied, const char *ack_at)
{
    char payload[200];
    int n = snprintf(payload, sizeof(payload),
        "{\"command_id\":\"%s\",\"device_id\":\"%s\","
        "\"status\":\"%s\",\"ack_at\":\"%s\"}",
        id, s_device_id, applied ? "applied" : "rejected", ack_at);
    esp_mqtt_client_publish(client, s_ack_topic, payload, n, 1, 0);
    ESP_LOGI(TAG, "ACK: %s", payload);
}

void command_init(const char *device_id)
{
    snprintf(s_device_id, sizeof(s_device_id), "%s", device_id);
    snprintf(s_cmd_topic, sizeof(s_cmd_topic), "pzir/course/%s/command", s_device_id);
    snprintf(s_ack_topic, sizeof(s_ack_topic), "pzir/course/%s/ack", s_device_id);
    gpio_reset_pin(LED_GPIO);
    gpio_set_direction(LED_GPIO, GPIO_MODE_OUTPUT);
    gpio_set_level(LED_GPIO, 0);
}

void command_subscribe(esp_mqtt_client_handle_t client)
{
    esp_mqtt_client_subscribe(client, s_cmd_topic, 1);
}

void command_handle(esp_mqtt_client_handle_t client, const char *topic, int topic_len,
                    const char *data, int data_len)
{
    char json[256], id[ID_LEN], action[16], expires[24], now_str[24];

    if (!topic || topic_len != (int)strlen(s_cmd_topic) ||
        memcmp(topic, s_cmd_topic, topic_len) != 0) return;
    if (data_len <= 0 || data_len >= (int)sizeof(json)) {
        ESP_LOGW(TAG, "bad payload size %d", data_len);
        return;
    }
    memcpy(json, data, data_len);
    json[data_len] = '\0';

    if (!json_str(json, "command_id", id, sizeof(id))) {
        ESP_LOGW(TAG, "no command_id: %s", json);
        return;
    }

    for (int i = 0; i < HISTORY_SIZE; i++) {
        if (strcmp(s_history[i].id, id) == 0) {   /* дубль: лише повторюємо ACK */
            send_ack(client, id, s_history[i].applied, s_history[i].ack_at);
            return;
        }
    }

    time_t now = time(NULL);
    struct tm tm;
    gmtime_r(&now, &tm);
    strftime(now_str, sizeof(now_str), "%Y-%m-%dT%H:%M:%SZ", &tm);

    bool applied = false;
    if (!json_str(json, "expires_at", expires, sizeof(expires)) || strlen(expires) != 20) {
        ESP_LOGW(TAG, "%s: bad expires_at", id);
    } else if (strcmp(now_str, expires) >= 0) {   /* однаковий формат UTC */
        ESP_LOGW(TAG, "%s: expired", id);
    } else if (!json_str(json, "action", action, sizeof(action))) {
        ESP_LOGW(TAG, "%s: no action", id);
    } else if (strcmp(action, "warning_on") == 0) {
        applied = gpio_set_level(LED_GPIO, 1) == ESP_OK;
    } else if (strcmp(action, "warning_off") == 0) {
        applied = gpio_set_level(LED_GPIO, 0) == ESP_OK;
    } else {
        ESP_LOGW(TAG, "%s: unknown action %s", id, action);
    }

    snprintf(s_history[s_next].id, ID_LEN, "%s", id);
    snprintf(s_history[s_next].ack_at, sizeof(s_history[s_next].ack_at), "%s", now_str);
    s_history[s_next].applied = applied;
    s_next = (s_next + 1) % HISTORY_SIZE;

    send_ack(client, id, applied, now_str);
}