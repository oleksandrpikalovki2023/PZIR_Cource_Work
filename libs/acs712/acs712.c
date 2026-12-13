#include <math.h>
#include <stdlib.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"
#include "esp_adc/adc_oneshot.h"
#include "esp_adc/adc_cali.h"
#include "esp_adc/adc_cali_scheme.h"
#include "acs712.h"

static const char *TAG = "acs712";

#define ADC_ATTEN          ADC_ATTEN_DB_12
#define ADC_RAW_SATURATED  4090      /* 12 біт: близько до 4095 -> вище діапазону АЦП */
#define DEFAULT_SAMPLES    16

struct acs712 {
    adc_oneshot_unit_handle_t adc;
    adc_cali_handle_t cali;
    bool cali_ok;
    adc_channel_t channel;
    float divider;
    float sens;
    int samples;
};

esp_err_t acs712_new(const acs712_config_t *cfg, acs712_handle_t *out)
{
    if (!cfg || !out || !cfg->adc || cfg->divider_ratio < 1.0f) return ESP_ERR_INVALID_ARG;

    adc_oneshot_chan_cfg_t ch_cfg = {
        .atten = ADC_ATTEN,
        .bitwidth = ADC_BITWIDTH_DEFAULT,
    };
    esp_err_t err = adc_oneshot_config_channel(cfg->adc, cfg->channel, &ch_cfg);
    if (err != ESP_OK) return err;

    struct acs712 *s = calloc(1, sizeof(*s));
    if (!s) return ESP_ERR_NO_MEM;

#if ADC_CALI_SCHEME_CURVE_FITTING_SUPPORTED
    adc_cali_curve_fitting_config_t cali_cfg = {
        .unit_id = cfg->unit, .chan = cfg->channel,
        .atten = ADC_ATTEN, .bitwidth = ADC_BITWIDTH_DEFAULT,
    };
    s->cali_ok = (adc_cali_create_scheme_curve_fitting(&cali_cfg, &s->cali) == ESP_OK);
#elif ADC_CALI_SCHEME_LINE_FITTING_SUPPORTED
    adc_cali_line_fitting_config_t cali_cfg = {
        .unit_id = cfg->unit,
        .atten = ADC_ATTEN, .bitwidth = ADC_BITWIDTH_DEFAULT,
    };
    s->cali_ok = (adc_cali_create_scheme_line_fitting(&cali_cfg, &s->cali) == ESP_OK);
#else
    s->cali_ok = false;
#endif
    if (!s->cali_ok) {
        ESP_LOGW(TAG, "ADC calibration unavailable, using rough estimate");
    }

    s->adc     = cfg->adc;
    s->channel = cfg->channel;
    s->divider = cfg->divider_ratio;
    s->sens    = cfg->sens_v_per_a > 0 ? cfg->sens_v_per_a : ACS712_SENS_V_PER_A;
    s->samples = cfg->samples > 0 ? cfg->samples : DEFAULT_SAMPLES;
    *out = s;

    ESP_LOGI(TAG, "ch%d: divider=%.2f sens=%.3f V/A samples=%d",
             (int)s->channel, s->divider, s->sens, s->samples);
    return ESP_OK;
}

static esp_err_t read_raw_avg(acs712_handle_t s, int *raw_avg)
{
    long sum = 0;
    for (int i = 0; i < s->samples; i++) {
        int raw;
        esp_err_t err = adc_oneshot_read(s->adc, s->channel, &raw);
        if (err != ESP_OK) 
            return err;
        sum += raw;
    }
    *raw_avg = (int)(sum / s->samples);
    return ESP_OK;
}

esp_err_t acs712_read_voltage(acs712_handle_t s, float *v_sensor)
{
    if (!s || !v_sensor) 
        return ESP_ERR_INVALID_STATE;

    int raw;
    esp_err_t err = read_raw_avg(s, &raw);
    if (err != ESP_OK) 
        return err;

    float v_pin;
    if (s->cali_ok) 
    {
        int mv;
        err = adc_cali_raw_to_voltage(s->cali, raw, &mv);
        if (err != ESP_OK) 
            return err;
        v_pin = mv / 1000.0f;
    } 
    else 
    {
        v_pin = raw * 3.1f / 4095.0f;
    }

    *v_sensor = v_pin * s->divider;
    ESP_LOGI(TAG, "ch%d raw=%d pin=%.3f V sensor=%.3f V", (int)s->channel, raw, v_pin, *v_sensor);

    if (raw >= ADC_RAW_SATURATED) 
    {
        ESP_LOGW(TAG, "ADC saturated (raw=%d): voltage above ADC range, check divider", raw);
        return ESP_ERR_INVALID_RESPONSE;
    }
    if (*v_sensor < ACS712_VOUT_MIN_V || *v_sensor > ACS712_VOUT_MAX_V) 
    {
        ESP_LOGW(TAG, "Vout=%.3f V outside %.1f...%.1f V (overload, wiring or divider)",
                 *v_sensor, ACS712_VOUT_MIN_V, ACS712_VOUT_MAX_V);
        return ESP_ERR_INVALID_RESPONSE;
    }
    return ESP_OK;
}

/*
 * Нуль береться ТІЛЬКИ з опорного датчика `ref` (через нього не тече струм).
 * Струм вимірювального датчика `meas`:  I = (V_meas - V_ref) / S_meas.
 */
esp_err_t acs712_read_current_ref(acs712_handle_t meas, acs712_handle_t ref, float *amps)
{
    if (!meas || !ref || !amps) 
        return ESP_ERR_INVALID_ARG;

    float v_zero;
    esp_err_t err = acs712_read_voltage(ref, &v_zero);
    if (err != ESP_OK) 
    {
        ESP_LOGW(TAG, "reference sensor invalid (%s), current not computed", esp_err_to_name(err));
        return err;
    }
    if (fabsf(v_zero - ACS712_ZERO_V_NOMINAL) > ACS712_ZERO_TOL_V) 
    {
        ESP_LOGW(TAG, "reference zero=%.3f V is outside %.2f +- %.2f V "
                 "(is there current through the reference sensor? is the divider ratio right?)",
                 v_zero, ACS712_ZERO_V_NOMINAL, ACS712_ZERO_TOL_V);
        return ESP_ERR_INVALID_RESPONSE;
    }

    float v;
    err = acs712_read_voltage(meas, &v);
    if (err != ESP_OK && err != ESP_ERR_INVALID_RESPONSE) 
        return err;

    *amps = (v - v_zero) / meas->sens;
    return err;
}