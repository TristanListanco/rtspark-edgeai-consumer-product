#include "window.h"

#include "semphr.h"

static ks_sample_t ring_s[WIN_RING];
static win_meta_t ring_m[WIN_RING];
static uint32_t total; /* samples pushed since boot */
static SemaphoreHandle_t lock;
static TaskHandle_t consumer;

void window_init(TaskHandle_t c)
{
    lock = xSemaphoreCreateMutex();
    configASSERT(lock != NULL);
    consumer = c;
}

void window_push(const icm20608_raw_t *imu, const ap3216c_reading_t *light, uint16_t light_age, uint8_t flags,
                 uint32_t t_ms, uint32_t cycles)
{
    if (lock == NULL) return;
    xSemaphoreTake(lock, portMAX_DELAY);
    const unsigned i = total % WIN_RING;
    ring_s[i] = (ks_sample_t){imu->ax, imu->ay, imu->az, imu->gx, imu->gy, imu->gz,
                              light->als_raw, light->ps, light->ir};
    ring_m[i] = (win_meta_t){t_ms, cycles, light_age, flags};
    const uint32_t n = ++total;
    xSemaphoreGive(lock);
    if (consumer != NULL && n % WIN_HOP == 0U) xTaskNotifyGive(consumer);
}

unsigned window_latest(ks_sample_t *s, win_meta_t *m, unsigned n, uint32_t *total_out)
{
    xSemaphoreTake(lock, portMAX_DELAY);
    const unsigned have = total < n ? (unsigned)total : n;
    const uint32_t start = total - have;
    for (unsigned k = 0; k < have; k++) {
        const unsigned i = (start + k) % WIN_RING;
        s[k] = ring_s[i];
        m[k] = ring_m[i];
    }
    if (total_out != NULL) *total_out = total;
    xSemaphoreGive(lock);
    return have;
}
