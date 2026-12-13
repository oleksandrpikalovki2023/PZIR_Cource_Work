#pragma once
#include <stddef.h>
#include "mqtt_client.h"

/* Налаштовує LED і теми command/ack. Викликати до старту MQTT. */
void command_init(const char *device_id);

/* Підписка на команди. Викликати на кожному MQTT_EVENT_CONNECTED. */
void command_subscribe(esp_mqtt_client_handle_t client);

/* Обробка MQTT_EVENT_DATA: перевірка, LED, ACK. */
void command_handle(esp_mqtt_client_handle_t client, const char *topic, int topic_len,
                    const char *data, int data_len);