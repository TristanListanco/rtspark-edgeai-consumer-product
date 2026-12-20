/*
 *  Task       Prio  Stack (words)  Activation                           Communication
 *  inference  3     768            notification from the sensor task    window (mutex) -> result queue (UI);
 *                                  every 100 samples (1 s hop);         ks_status event group (fault bits)
 *                                  1.5 s timeout = no data
 *
 * Per window: validate (same rules as the M4 cleaning) -> features -> model ->
 * confidence threshold -> 2-of-3 vote. An invalid window gives SENSOR FAULT and no
 * prediction (concept AC8).
 */
#ifndef INFERENCE_H
#define INFERENCE_H

#include <stdbool.h>
#include <stdint.h>

#include "FreeRTOS.h"
#include "ks_features.h"
#include "model.h"
#include "queue.h"

/* Post-processing, declared before any data exists. Change only on training-set
 * cross-validation evidence, never on test or system-test results. */
#define INF_CONF_MIN_PCT 60U   /* below: UNCERTAIN, which never raises an alert */
#define INF_VOTE_N       3U    /* the state changes when 2 of the last 3 windows agree */
/* Validation: the M4 cleaning rules (ml/check_dataset.py), applied to every window */
#define INF_MAX_DT_MS     15U  /* > 1.5 sample periods = a missing sample */
#define INF_STUCK_FRAMES  50U  /* identical 6-axis frames in a row */
#define INF_LIGHT_STALE_MS 300U
#define INF_SAT_MAX       10U  /* > 5 % clipped samples: ROUGH by rule (never in training data) */
#define INF_NODATA_MS     1500U

/* States beyond the four classes */
enum { KS_UNCERTAIN = 4, KS_FAULT = 5, KS_STARTING = 6, KS_N_STATES = 7 };
extern const char *const ks_state_names[KS_N_STATES];

#define INF_FAULT_IMU_GAP   0x01U
#define INF_FAULT_IMU_STUCK 0x02U
#define INF_FAULT_LIGHT     0x04U
#define INF_FAULT_NODATA    0x08U

typedef struct {
    uint32_t n;          /* window number since boot */
    uint32_t end_ms;     /* timestamp of the newest sample */
    uint32_t end_cycles; /* DWT count at the newest sample */
    uint32_t cycles;     /* features + classifier, DWT cycles */
    int16_t f[KS_N_FEATURES];
    uint16_t p_pm[KS_N_CLASSES]; /* model probabilities, per mille */
    int8_t raw;          /* this window: class, KS_UNCERTAIN or KS_FAULT */
    int8_t state;        /* after the vote */
    int8_t model_cls;    /* argmax, even when below the threshold */
    uint8_t conf_pct;
    uint8_t fault;       /* INF_FAULT_* */
    uint8_t votes;       /* how many of the last INF_VOTE_N agree with state */
    uint16_t max_gap_ms, stuck_run, saturated, light_age_max;
    bool by_rule;        /* ROUGH from the saturation rule, not the model */
    bool forced;         /* test hook `infer force` */
} infer_result_t;

void inference_start(void);
QueueHandle_t inference_results(void);
void inference_print_stats(void);
void inference_reset_stats(void);
void inference_set_trace(bool on);
bool inference_trace(void);
/* Test hook for the decision logic: the next n windows report class `cls` (marked FORCED). */
void inference_force(int cls, unsigned n);
/* The UI reports when an output (LCD/LED/buzzer) changed for a result; returns the
 * response time in us (0 if the result has no sample to measure from). */
uint32_t inference_note_response(const infer_result_t *r, uint32_t now_cycles);

/* Percentile helper shared with the stats printers: sorts v in place (n <= 256),
 * nearest-rank percentile. */
uint32_t stats_percentile(uint32_t *v, unsigned n, unsigned pct);

#endif /* INFERENCE_H */
