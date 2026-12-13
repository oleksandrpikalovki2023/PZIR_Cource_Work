idf_component_register(SRCS "acs712.c"
                       INCLUDE_DIRS "."
                       REQUIRES esp_adc
                       PRIV_REQUIRES freertos log)