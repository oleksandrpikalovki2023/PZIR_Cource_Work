#pragma once
#include <stdbool.h>
#include "freertos/FreeRTOS.h"

/* Запускає WiFi STA і автоматично перепідключається. */
void wifi_manager_init(const char *ssid, const char *password);

/* true, якщо є IP-адреса. */
bool wifi_manager_is_connected(void);

/* Блокує до підключення або до таймауту (portMAX_DELAY = без ліміту). */
bool wifi_manager_wait_connected(TickType_t timeout);