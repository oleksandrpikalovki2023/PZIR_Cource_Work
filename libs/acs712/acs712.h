#pragma once
#include <stdbool.h>
#include "esp_err.h"
#include "esp_adc/adc_oneshot.h"

/*
 * Двонаправлений датчик струму ACS712 (живлення 5 В).
 * Параметри взято з графіка "Output Voltage versus Sensed Current":
 *   Ip =  0 A  -> Vout ~ 2.50 V
 *   Ip = +10 A -> Vout ~ 4.4  V
 *   Ip = -10 A -> Vout ~ 0.65 V   =>  чутливість ~ 0.185 V/A
 * Криві для -40...150 C майже збігаються (відхилення до ~0.07 V на краях).
 */
#define ACS712_ZERO_V_NOMINAL  2.50f   /* Vout при 0 A */
#define ACS712_SENS_V_PER_A    0.185f  /* V на ампер */
#define ACS712_VOUT_MIN_V      0.50f   /* нижче: насичення або обрив */
#define ACS712_VOUT_MAX_V      4.50f   /* вище: насичення */
#define ACS712_ZERO_TOL_V      0.20f   /* допуск нуля опорного датчика */
#define ACS712_RANGE_A         10.0f   /* діапазон, показаний на графіку */

typedef struct {
    adc_oneshot_unit_handle_t adc; /* спільний ADC unit, створює викликач */
    adc_unit_t    unit;           /* ADC_UNIT_1 (ADC2 не працює разом із WiFi) */
    adc_channel_t channel;        /* ADC_CHANNEL_6 = GPIO34 на ESP32 */
    float divider_ratio;          /* (R1+R2)/R2 дільника між датчиком і піном */
    float sens_v_per_a;           /* 0 -> ACS712_SENS_V_PER_A */
    int   samples;                /* кількість зчитувань для усереднення, 0 -> 16 */
} acs712_config_t;

typedef struct acs712 *acs712_handle_t;

/* Створює окремий датчик. Викликати по одному разу на кожен ACS712. */
esp_err_t acs712_new(const acs712_config_t *cfg, acs712_handle_t *out);

/* Напруга на ВИХОДІ датчика (з урахуванням дільника), В.
 * ESP_ERR_INVALID_RESPONSE: насичення АЦП або Vout поза 0.5...4.5 В
 * (значення при цьому все одно записується). */
esp_err_t acs712_read_voltage(acs712_handle_t s, float *v_sensor);

/* Струм зі знаком, А, вимірювального датчика `meas`.
 * Нуль береться ТІЛЬКИ з опорного датчика `ref` (струм через нього 0 А):
 *   I = (V_meas - V_ref) / S_meas.
 * Опорний датчик читається першим. Якщо він дає помилку або нуль поза
 * 2.5 +- 0.2 В, струм не обчислюється, *amps не змінюється, повертається помилка.
 * Для вимірювального датчика ті самі коди помилок, що й у acs712_read_voltage. */
esp_err_t acs712_read_current_ref(acs712_handle_t meas, acs712_handle_t ref, float *amps);