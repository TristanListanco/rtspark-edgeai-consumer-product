/*
 * System status flags (FreeRTOS event group), set by the task that detects a
 * condition and read by the UI and the CLI:
 *   inference task: ST_FAULT_IMU, ST_FAULT_LIGHT    env task (climate): ST_FAULT_ENV, ST_STORAGE_WARN
 *   UI task (product logic): ST_ARMED, ST_ALARM, ST_UNREAD
 */
#ifndef STATUS_H
#define STATUS_H

#include "FreeRTOS.h"
#include "event_groups.h"

#define ST_ARMED        (1U << 0)
#define ST_ALARM        (1U << 1)
#define ST_FAULT_IMU    (1U << 2)
#define ST_FAULT_LIGHT  (1U << 3)
#define ST_FAULT_ENV    (1U << 4)
#define ST_STORAGE_WARN (1U << 5)
#define ST_UNREAD       (1U << 6)

extern EventGroupHandle_t ks_status;
void status_init(void);

#endif /* STATUS_H */
