/*
 * Sliding sample window for the classifier (M6). The sensor task pushes every
 * successful IMU sample with the most recent light reading completed before it:
 * the same pairing ml/capture.py records (docs/03-feature-spec.md). Every WIN_HOP
 * samples it notifies the inference task. A failed IMU read pushes nothing, so it
 * shows up as a timestamp gap, as in the M4 data.
 */
#ifndef WINDOW_H
#define WINDOW_H

#include <stdbool.h>
#include <stdint.h>

#include "FreeRTOS.h"
#include "drivers/ap3216c.h"
#include "drivers/icm20608.h"
#include "ks_features.h"
#include "task.h"

#define WIN_RING 256U /* > KS_WINDOW */
#define WIN_HOP  100U /* 1 s at 100 Hz */

#define WIN_F_LIGHT_ERR 0x01U /* a light read failed since the previous IMU sample */
#define WIN_F_NO_LIGHT  0x02U /* no light reading yet (light values are zero) */
#define WIN_AGE_NONE    0xFFFFU

typedef struct {
    uint32_t t_ms;        /* HAL tick after the IMU read */
    uint32_t cycles;      /* DWT count at the same moment (for response latency) */
    uint16_t light_age;   /* ms since that light reading, WIN_AGE_NONE if none */
    uint8_t flags;        /* WIN_F_* */
} win_meta_t;

void window_init(TaskHandle_t consumer);
void window_push(const icm20608_raw_t *imu, const ap3216c_reading_t *light, uint16_t light_age, uint8_t flags,
                 uint32_t t_ms, uint32_t cycles);
/* Copies the newest n samples, oldest first. Returns how many exist (fewer than n
 * right after boot); *total = samples pushed since boot. */
unsigned window_latest(ks_sample_t *s, win_meta_t *m, unsigned n, uint32_t *total);

#endif /* WINDOW_H */
