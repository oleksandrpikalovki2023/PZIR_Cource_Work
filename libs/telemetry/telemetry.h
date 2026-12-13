#pragma once
#include <stdint.h>

/* Створює таску, яка кожні period_ms публікує JSON у topic на брокер. */
void telemetry_start(const char *broker_uri, const char *topic, uint32_t period_ms);