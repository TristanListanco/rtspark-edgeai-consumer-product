/*
 * On-target footprint/timing check for M5 (runs in the CLI task, 4 KB stack).
 * Output lines, parsed by ml/footprint.py:
 *   model: I,<placeholder 0|1>,<trees>,<nodes>,<leaves>,<table bytes>,<spec>
 *   model: F,<26 features>
 *   model: P,<class>,<proba x1000 per class>      model: B,<baseline class>
 *   model: T,<what>,<reps>,<min>,<median>,<max>,<cpu MHz>   (DWT cycles)
 */
#include "model_bench.h"

#include <stdio.h>
#include <string.h>

#include "FreeRTOS.h"
#include "console.h"
#include "cycles.h"
#include "model.h"
#include "task.h"

#define MAX_REPS 200U

static void sort_u32(uint32_t *v, unsigned n)
{
    for (unsigned i = 1; i < n; i++) {
        uint32_t x = v[i];
        unsigned j = i;
        while (j > 0 && v[j - 1] > x) {
            v[j] = v[j - 1];
            j--;
        }
        v[j] = x;
    }
}

static uint32_t cycles[MAX_REPS]; /* one buffer, reused per stage: 800 bytes of .bss */

/* Sorts the measurements, prints them, returns the median */
static uint32_t report(const char *what, unsigned n)
{
    sort_u32(cycles, n);
    unsigned mhz = SystemCoreClock / 1000000U;
    const uint32_t tenths = (cycles[n / 2] * 10U + mhz / 2U) / mhz; /* median in 0.1 us, rounded */
    console_printf("model: T,%s,%u,%lu,%lu,%lu,%u  (median %lu.%lu us)", what, n, cycles[0], cycles[n / 2],
                   cycles[n - 1], mhz, tenths / 10U, tenths % 10U);
    return cycles[n / 2];
}

void model_print_info(void)
{
    ks_model_info_t mi;
    ks_model_info(&mi);
    console_printf("model: %s%s", mi.placeholder ? "PLACEHOLDER (not trained on the dataset): " : "", mi.description);
    console_printf("model: I,%d,%u,%u,%u,%u,%u", mi.placeholder ? 1 : 0, mi.trees, mi.nodes, mi.leaves,
                   mi.table_bytes, mi.feature_spec);
    console_printf("model: baseline ROUGH if acc_mag_max > %d, OPENED if als_max > %d, CARRIED if acc_mag_std > %d",
                   mi.base_rough_acc_max, mi.base_opened_als_max, mi.base_carried_acc_std);
}

void model_bench(unsigned reps)
{
    if (reps == 0 || reps > MAX_REPS) reps = 100;
    int16_t f[KS_N_FEATURES];
    float p[KS_N_CLASSES];
    model_print_info();
    ks_features(ks_ref_window, KS_WINDOW, f);
    const int cls = ks_classify(f, p);
    const int base = ks_baseline(f);

    char buf[200];
    int n = snprintf(buf, sizeof buf, "model: F");
    for (int k = 0; k < KS_N_FEATURES && n < (int)sizeof buf; k++) n += snprintf(buf + n, sizeof buf - n, ",%d", f[k]);
    console_printf("%s", buf);
    console_printf("model: P,%d,%d,%d,%d,%d  (%s)", cls, (int)(p[0] * 1000.0f + 0.5f), (int)(p[1] * 1000.0f + 0.5f),
                   (int)(p[2] * 1000.0f + 0.5f), (int)(p[3] * 1000.0f + 0.5f),
                   cls >= 0 ? ks_class_names[cls] : "error");
    console_printf("model: B,%d  (%s)", base, base >= 0 ? ks_class_names[base] : "error");

    /* Each stage timed on its own; the scheduler is suspended inside each run (no task
     * switch), interrupts still run, so max includes ISR time */
    int16_t g[KS_N_FEATURES];
    float q[KS_N_CLASSES];
    volatile int sink = 0;
    for (unsigned r = 0; r < reps; r++) {
        vTaskSuspendAll();
        uint32_t t0 = cycles_now();
        ks_features(ks_ref_window, KS_WINDOW, g);
        cycles[r] = cycles_now() - t0;
        (void)xTaskResumeAll();
    }
    const uint32_t m_feat = report("features", reps);
    for (unsigned r = 0; r < reps; r++) {
        vTaskSuspendAll();
        uint32_t t0 = cycles_now();
        sink += ks_classify(f, q);
        cycles[r] = cycles_now() - t0;
        (void)xTaskResumeAll();
    }
    const uint32_t m_cls = report("classify", reps);
    for (unsigned r = 0; r < reps; r++) {
        vTaskSuspendAll();
        uint32_t t0 = cycles_now();
        sink += ks_baseline(f);
        cycles[r] = cycles_now() - t0;
        (void)xTaskResumeAll();
    }
    (void)report("baseline", reps);
    (void)sink;
    const unsigned mhz = SystemCoreClock / 1000000U;
    console_printf("model: window-to-decision %lu us median (features + classify) of a %u ms hop",
                   (m_feat + m_cls + mhz / 2U) / mhz, 1000U);
}
