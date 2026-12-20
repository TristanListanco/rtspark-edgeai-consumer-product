#include "inference.h"

#include <string.h>

#include "console.h"
#include "cycles.h"
#include "status.h"
#include "task.h"
#include "window.h"

#define STAT_N 256U

const char *const ks_state_names[KS_N_STATES] = {"IDLE", "CARRIED", "OPENED", "ROUGH", "UNCERTAIN", "FAULT",
                                                 "STARTING"};

static TaskHandle_t task;
static QueueHandle_t result_q;
static ks_sample_t win[KS_WINDOW];
static win_meta_t meta[KS_WINDOW];
static volatile bool trace;
static volatile int force_cls = -1;
static volatile unsigned force_left;

/* statistics (written by the inference and UI tasks, read by the CLI) */
static uint32_t inf_cyc[STAT_N], resp_cyc[STAT_N], scratch[STAT_N];
static uint32_t n_inf, n_resp, n_windows, n_results_dropped, n_rule_rough, n_uncertain;
static uint32_t n_raw[KS_N_CLASSES], n_fault[4];
static uint32_t inf_max, resp_max;

uint32_t stats_percentile(uint32_t *v, unsigned n, unsigned pct)
{
    if (n == 0) return 0;
    for (unsigned i = 1; i < n; i++) { /* insertion sort: n <= 256, called from the CLI only */
        uint32_t x = v[i];
        unsigned j = i;
        for (; j > 0 && v[j - 1] > x; j--) v[j] = v[j - 1];
        v[j] = x;
    }
    unsigned rank = (pct * n + 99U) / 100U; /* nearest rank: ceil(p/100 * n) */
    return v[(rank == 0 ? 1 : rank) - 1U];
}

static bool same_imu(const ks_sample_t *a, const ks_sample_t *b)
{
    return a->ax == b->ax && a->ay == b->ay && a->az == b->az && a->gx == b->gx && a->gy == b->gy && a->gz == b->gz;
}

static bool clipped(const ks_sample_t *s)
{
    const int16_t v[6] = {s->ax, s->ay, s->az, s->gx, s->gy, s->gz};
    for (unsigned i = 0; i < 6; i++)
        if (v[i] == INT16_MAX || v[i] == INT16_MIN) return true;
    return false;
}

/* The M4 cleaning rules, per window. Returns INF_FAULT_* bits. */
static uint8_t validate(infer_result_t *r)
{
    uint8_t fault = 0;
    uint16_t gap = 0, run = 1, best = 1, sat = 0, age_max = 0;
    for (unsigned i = 0; i < KS_WINDOW; i++) {
        if (i > 0) {
            uint32_t dt = meta[i].t_ms - meta[i - 1].t_ms;
            if (dt > gap) gap = (uint16_t)(dt > 0xFFFFU ? 0xFFFFU : dt);
            run = same_imu(&win[i], &win[i - 1]) ? (uint16_t)(run + 1U) : 1U;
            if (run > best) best = run;
        }
        if (clipped(&win[i])) sat++;
        if (meta[i].light_age > age_max) age_max = meta[i].light_age;
        if (meta[i].flags & (WIN_F_LIGHT_ERR | WIN_F_NO_LIGHT)) fault |= INF_FAULT_LIGHT;
    }
    if (gap > INF_MAX_DT_MS) fault |= INF_FAULT_IMU_GAP;
    if (best >= INF_STUCK_FRAMES) fault |= INF_FAULT_IMU_STUCK;
    if (age_max > INF_LIGHT_STALE_MS) fault |= INF_FAULT_LIGHT;
    r->max_gap_ms = gap;
    r->stuck_run = best;
    r->saturated = sat;
    r->light_age_max = age_max;
    return fault;
}

static void set_fault_bits(uint8_t fault)
{
    const EventBits_t imu = (fault & (INF_FAULT_IMU_GAP | INF_FAULT_IMU_STUCK | INF_FAULT_NODATA)) ? ST_FAULT_IMU : 0;
    const EventBits_t light = (fault & INF_FAULT_LIGHT) ? ST_FAULT_LIGHT : 0;
    xEventGroupClearBits(ks_status, (ST_FAULT_IMU | ST_FAULT_LIGHT) & ~(imu | light));
    if (imu | light) xEventGroupSetBits(ks_status, imu | light);
}

/* 2-of-3 vote over the raw outputs. UNCERTAIN keeps the previous state; a fault
 * shows at once and restarts the vote. */
static void vote(infer_result_t *r)
{
    static int8_t hist[INF_VOTE_N];
    static unsigned hist_n;
    static int8_t state = KS_STARTING;

    if (r->raw == KS_FAULT) {
        hist_n = 0;
        state = KS_FAULT;
    } else {
        memmove(&hist[1], &hist[0], (INF_VOTE_N - 1U) * sizeof hist[0]);
        hist[0] = r->raw;
        if (hist_n < INF_VOTE_N) hist_n++;
        if (state == KS_FAULT) state = KS_STARTING;
        if (r->raw < KS_N_CLASSES) {
            unsigned agree = 0;
            for (unsigned i = 0; i < hist_n; i++) agree += hist[i] == r->raw;
            if (agree >= 2U) state = r->raw;
        }
    }
    unsigned agree = 0;
    for (unsigned i = 0; i < hist_n; i++) agree += hist[i] == state;
    r->state = state;
    r->votes = (uint8_t)agree;
}

static void classify(infer_result_t *r)
{
    float p[KS_N_CLASSES] = {0};
    uint32_t c0 = cycles_now();
    ks_features(win, KS_WINDOW, r->f);
    int cls = ks_classify(r->f, p);
    r->cycles = cycles_now() - c0;
    for (unsigned k = 0; k < KS_N_CLASSES; k++) r->p_pm[k] = (uint16_t)(p[k] * 1000.0f + 0.5f);
    r->model_cls = (int8_t)cls;
    r->conf_pct = (cls >= 0) ? (uint8_t)(p[cls] * 100.0f + 0.5f) : 0U;
    if (cls < 0) {
        r->raw = KS_UNCERTAIN;
    } else if (r->saturated > INF_SAT_MAX) { /* sensor clipped: a violent impact, outside the training data */
        r->raw = KS_ROUGH;
        r->by_rule = true;
        r->conf_pct = 100;
    } else {
        r->raw = (r->conf_pct >= INF_CONF_MIN_PCT) ? (int8_t)cls : (int8_t)KS_UNCERTAIN;
    }
    if (force_left > 0U) {
        r->raw = (int8_t)force_cls;
        r->conf_pct = 100;
        r->forced = true;
        force_left--;
    }
}

static void count(const infer_result_t *r)
{
    taskENTER_CRITICAL();
    n_windows++;
    if (r->raw == KS_FAULT) {
        for (unsigned b = 0; b < 4; b++) n_fault[b] += (r->fault >> b) & 1U;
    } else {
        inf_cyc[n_inf % STAT_N] = r->cycles;
        n_inf++;
        if (r->cycles > inf_max) inf_max = r->cycles;
        if (r->raw == KS_UNCERTAIN) n_uncertain++;
        else n_raw[r->raw]++;
        n_rule_rough += r->by_rule;
    }
    taskEXIT_CRITICAL();
}

static void print_trace(const infer_result_t *r)
{
    /* one machine-readable line per window, for the M7 analysis scripts */
    console_printf("I,%lu,%lu,%s,%s,%u,%u,%u,%u,%u,%u,%02x,%lu,%u,%u,%u,%s%s%s", r->n, r->end_ms,
                   ks_state_names[r->raw], ks_state_names[r->state], r->votes, r->conf_pct, r->p_pm[0], r->p_pm[1],
                   r->p_pm[2], r->p_pm[3], r->fault, r->cycles, r->max_gap_ms, r->stuck_run, r->saturated,
                   r->model_cls >= 0 ? ks_state_names[r->model_cls] : "-", r->by_rule ? ",rule" : "",
                   r->forced ? ",forced" : "");
}

static void inference_task(void *arg)
{
    (void)arg;
    uint32_t n = 0;
    bool seen_data = false;
    for (;;) {
        infer_result_t r = {0};
        uint32_t got = ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(INF_NODATA_MS));
        if (got == 0U) { /* no IMU sample for 1.5 s: sensor dead or every read failing */
            if (!seen_data && HAL_GetTick() < 5000U) continue; /* still booting */
            r.n = ++n;
            r.fault = INF_FAULT_NODATA;
            r.end_ms = HAL_GetTick();
        } else {
            uint32_t total = 0;
            unsigned have = window_latest(win, meta, KS_WINDOW, &total);
            seen_data = true;
            if (have < KS_WINDOW) continue; /* first second after boot */
            r.n = ++n;
            r.end_ms = meta[KS_WINDOW - 1].t_ms;
            r.end_cycles = meta[KS_WINDOW - 1].cycles;
            r.fault = validate(&r);
        }
        if (r.fault) {
            r.raw = KS_FAULT;
            r.model_cls = -1;
        } else {
            classify(&r);
        }
        vote(&r);
        set_fault_bits(r.fault);
        count(&r);
        if (xQueueSend(result_q, &r, 0) != pdPASS) {
            taskENTER_CRITICAL();
            n_results_dropped++;
            taskEXIT_CRITICAL();
        }
        if (trace) print_trace(&r);
    }
}

uint32_t inference_note_response(const infer_result_t *r, uint32_t now_cycles)
{
    if (r->raw == KS_FAULT && r->fault == INF_FAULT_NODATA) return 0; /* no sample to measure from */
    uint32_t c = now_cycles - r->end_cycles;
    taskENTER_CRITICAL();
    resp_cyc[n_resp % STAT_N] = c;
    n_resp++;
    if (c > resp_max) resp_max = c;
    taskEXIT_CRITICAL();
    return c / (SystemCoreClock / 1000000U);
}

static void print_dist(const char *what, const uint32_t *ring, uint32_t total, uint32_t max_ever)
{
    unsigned n = total < STAT_N ? (unsigned)total : STAT_N;
    taskENTER_CRITICAL();
    memcpy(scratch, ring, n * sizeof scratch[0]);
    taskEXIT_CRITICAL();
    if (n == 0) {
        console_printf("  %-9s no data yet", what);
        return;
    }
    const uint32_t mhz = SystemCoreClock / 1000000U;
    uint32_t med = stats_percentile(scratch, n, 50), p95 = stats_percentile(scratch, n, 95);
    uint32_t mx = scratch[n - 1];
    console_printf("  %-9s last %u: median %lu.%lu us, p95 %lu.%lu us, max %lu.%lu us (cycles %lu / %lu / %lu); "
                   "max since reset %lu.%lu us, n=%lu",
                   what, n, med / mhz, (med % mhz) * 10U / mhz, p95 / mhz, (p95 % mhz) * 10U / mhz, mx / mhz,
                   (mx % mhz) * 10U / mhz, med, p95, mx, max_ever / mhz, (max_ever % mhz) * 10U / mhz, total);
}

void inference_print_stats(void)
{
    ks_model_info_t mi;
    ks_model_info(&mi);
    console_printf("inference: model %s (%s); conf >= %u %%, 2-of-%u vote", mi.placeholder ? "PLACEHOLDER" : "trained",
                   mi.description, INF_CONF_MIN_PCT, INF_VOTE_N);
    console_printf("  windows %lu: IDLE %lu, CARRIED %lu, OPENED %lu, ROUGH %lu (%lu by saturation rule), "
                   "UNCERTAIN %lu; results dropped %lu",
                   n_windows, n_raw[0], n_raw[1], n_raw[2], n_raw[3], n_rule_rough, n_uncertain, n_results_dropped);
    console_printf("  invalid windows: IMU gap %lu, IMU stuck %lu, light %lu, no data %lu", n_fault[0], n_fault[1],
                   n_fault[2], n_fault[3]);
    print_dist("infer", inf_cyc, n_inf, inf_max);
    print_dist("response", resp_cyc, n_resp, resp_max);
    console_printf("  infer = features + model (DWT); response = newest sample of the window -> LCD/LED updated");
}

void inference_reset_stats(void)
{
    taskENTER_CRITICAL();
    n_inf = n_resp = n_windows = n_results_dropped = n_rule_rough = n_uncertain = 0;
    inf_max = resp_max = 0;
    memset(n_raw, 0, sizeof n_raw);
    memset(n_fault, 0, sizeof n_fault);
    taskEXIT_CRITICAL();
}

void inference_set_trace(bool on) { trace = on; }
bool inference_trace(void) { return trace; }

void inference_force(int cls, unsigned n)
{
    taskENTER_CRITICAL();
    force_cls = cls;
    force_left = n;
    taskEXIT_CRITICAL();
}

QueueHandle_t inference_results(void)
{
    return result_q;
}

void inference_start(void)
{
    result_q = xQueueCreate(4, sizeof(infer_result_t));
    configASSERT(result_q != NULL);
    BaseType_t ok = xTaskCreate(inference_task, "inference", 768, NULL, 3, &task);
    configASSERT(ok == pdPASS);
    window_init(task);
}
