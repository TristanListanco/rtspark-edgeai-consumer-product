/*
 *  Task  Prio  Stack (words)  Activation                               Communication
 *  ui    2     1024           queue set: key_q (keys task), result_q   eventlog_post() -> logger task;
 *                             (inference), cmd_q (CLI); or every       ks_status event group (mode bits);
 *                             100 ms for timers and blinking           sensors_get() snapshot
 *
 * The product: runs the decision logic (product.c), and shows the state, the
 * confidence, what was sensed and why on the LCD, with LED colours and buzzer
 * patterns. Keys follow docs/01-concept.md section 5.2. Holding DOWN (or the CLI
 * "diag" command) shows the M3 self-test; LEFT/RIGHT page through the screens,
 * one of which is the live sensor page.
 */
#include "ui.h"

#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "FreeRTOS.h"
#include "capture.h"
#include "console.h"
#include "cycles.h"
#include "diag.h"
#include "drivers/buzzer.h"
#include "drivers/keys.h"
#include "drivers/lcd.h"
#include "drivers/rtc.h"
#include "drivers/ws2812.h"
#include "eventlog.h"
#include "inference.h"
#include "queue.h"
#include "sensors.h"
#include "status.h"
#include "task.h"
#include "window.h"

#define TICK_MS      100U
#define REFRESH_MS   250U
#define COLS         30   /* 240 px / 8 px */
#define LVL          24U  /* WS2812 brightness: comfortable to look at */
#define ROW_Y(r)     ((uint16_t)(52 + (r) * 16))
#define SUMMARY_MS   10000U

#define KEY_SHOW_DIAG KEY_COUNT /* synthetic event posted by ui_show_diag() */

typedef enum { SCR_STATUS, SCR_EVENTS, SCR_STORAGE, SCR_SENSORS, SCR_COUNT } screen_t;
static const char *const screen_names[SCR_COUNT] = {"STATUS", "EVENTS", "STORAGE", "SENSORS"};

static QueueHandle_t key_q, cmd_q, result_q;
static QueueSetHandle_t qset;
static lcd_info_t lcd_id;
static bool diag_mode;
static diag_item_t diag_items[DIAG_MAX_ITEMS];

static product_t prod, prod_copy;
static infer_result_t last;           /* newest classifier result */
static infer_result_t last_valid;     /* newest window that passed validation */
static bool have_result, have_valid;
static screen_t screen;
static bool redraw_all = true;
static uint32_t summary_until, action_ms;
static char action[COLS + 1] = "";    /* why the box last did something */
static int16_t tilt_ref[3] = {0, 0, ICM20608_ACCEL_LSB_PER_G};
static bool calibrated;
static uint32_t next_alarm_ms, next_alert_ms, next_tick_ms;
static uint32_t env_samples_seen;
static int32_t t_min = INT32_MAX, t_max = INT32_MIN, rh_min = INT32_MAX, rh_max = INT32_MIN;
static int16_t hist_t[6], hist_rh[6];
static unsigned hist_n;
static uint32_t hist_last_ms;
static uint32_t led_last = 0xFFFFFFFFU;

/* ---- helpers --------------------------------------------------------------------- */

static void text_row(uint16_t y, uint16_t fg, uint16_t bg, uint8_t scale, unsigned cols, const char *fmt, ...)
    __attribute__((format(printf, 6, 7)));
static void text_row(uint16_t y, uint16_t fg, uint16_t bg, uint8_t scale, unsigned cols, const char *fmt, ...)
{
    char buf[COLS + 1];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    if (cols > COLS) cols = COLS;
    for (unsigned i = (n < 0 ? 0U : (unsigned)n); i < cols; i++) buf[i] = ' '; /* pad: erase old text */
    buf[cols] = '\0';
    lcd_text(0, y, buf, fg, bg, scale);
}

#define line(row, fg, ...) text_row(ROW_Y(row), (fg), COLOR_BLACK, 1, COLS, __VA_ARGS__)

static uint16_t health_color(sensor_health_t h)
{
    return (h == SENSOR_OK) ? COLOR_GREEN : COLOR_RED;
}

/* value in 1/scale units -> "+1.23" style text with `dec` decimals */
static const char *fx(char *buf, size_t size, int32_t v, int32_t scale, int dec)
{
    uint32_t mag = (uint32_t)labs(v);
    snprintf(buf, size, "%c%lu.%0*lu", v < 0 ? '-' : '+', mag / (uint32_t)scale, dec,
             (mag % (uint32_t)scale) / (uint32_t)(dec == 1 ? scale / 10 : scale / 100));
    return buf;
}

static uint32_t rng_u32(void)
{
    if (!(RCC->AHB2ENR & RCC_AHB2ENR_RNGEN)) {
        RCC->AHB2ENR |= RCC_AHB2ENR_RNGEN;
        RNG->CR |= RNG_CR_RNGEN;
    }
    for (unsigned i = 0; i < 1000U; i++) {
        if (RNG->SR & (RNG_SR_SEIS | RNG_SR_CEIS)) break;
        if (RNG->SR & RNG_SR_DRDY) return RNG->DR;
    }
    return cycles_now() * 2654435761U ^ HAL_GetTick(); /* RNG not running: weaker fallback */
}

/* What was sensed, in units a person reads (for the LCD and the event log) */
typedef struct {
    int32_t peak_mg, std_mg, lux, tilt_deg, rot_dps, prox;
} sensed_t;

static sensed_t sensed(const infer_result_t *r)
{
    sensed_t s = {0};
    s.peak_mg = r->f[3] * 1000 / ICM20608_ACCEL_LSB_PER_G;
    s.std_mg = r->f[1] * 1000 / ICM20608_ACCEL_LSB_PER_G;
    s.lux = ((int32_t)(uint16_t)r->f[21] * 788 + 5000) / 10000; /* ALS range 1: 0.0788 lx/count */
    s.rot_dps = r->f[15] * 10 / ICM20608_GYRO_LSB_PER_DPS_X10;
    s.prox = r->f[24];
    float ax = r->f[7], ay = r->f[8], az = r->f[9];
    float rx = tilt_ref[0], ry = tilt_ref[1], rz = tilt_ref[2];
    float na = sqrtf(ax * ax + ay * ay + az * az), nr = sqrtf(rx * rx + ry * ry + rz * rz);
    if (na > 1.0f && nr > 1.0f) {
        float c = (ax * rx + ay * ry + az * rz) / (na * nr);
        c = c > 1.0f ? 1.0f : (c < -1.0f ? -1.0f : c);
        s.tilt_deg = (int32_t)(acosf(c) * 57.29578f + 0.5f);
    }
    return s;
}

static void set_action(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void set_action(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(action, sizeof action, fmt, ap);
    va_end(ap);
    action_ms = HAL_GetTick();
}

/* ---- outputs ----------------------------------------------------------------------- */

static void play(uint8_t snd)
{
    static const uint16_t care[] = {60, 60, 60, 60, 60}, alert[] = {150, 100, 150, 100, 150},
                          alarm[] = {250, 100, 250, 100, 250, 100, 250}, fault[] = {40, 40, 40, 40, 300},
                          reminder[] = {400}, ok[] = {60, 60, 200}, error[] = {600}, arming[] = {100, 100, 100},
                          armed[] = {100, 100, 100, 100, 400}, tick[] = {30};
    static const struct { const uint16_t *p; uint8_t n; } pat[SND_COUNT] = {
        [SND_CARE] = {care, 5}, [SND_ALERT] = {alert, 5}, [SND_ALARM] = {alarm, 7}, [SND_FAULT] = {fault, 5},
        [SND_REMINDER] = {reminder, 1}, [SND_OK] = {ok, 3}, [SND_ERROR] = {error, 1}, [SND_ARMING] = {arming, 3},
        [SND_ARMED] = {armed, 5}, [SND_TICK] = {tick, 1},
    };
    static const char *const names[SND_COUNT] = {"NONE", "CARE", "ALERT", "ALARM", "FAULT", "REMINDER",
                                                 "OK", "ERROR", "ARMING", "ARMED", "TICK"};
    if (snd == SND_NONE || snd >= SND_COUNT || pat[snd].p == NULL) return;
    if (capture_active()) return; /* dataset recording: no product sounds */
    buzzer_play(pat[snd].p, pat[snd].n);
    if (inference_trace()) console_printf("U,sound,%s", names[snd]); /* M7: observed response */
}

static void led_set(uint8_t r, uint8_t g, uint8_t b)
{
    uint32_t v = ((uint32_t)r << 16) | ((uint32_t)g << 8) | b;
    if (v == led_last) return;
    ws2812_fill(r, g, b);
    if (ws2812_show()) led_last = v;
}

/*
 * LED matrix: one indicator at a time, all 19 LEDs in one colour, all at the same brightness.
 *   Colour = what it is about: green disarmed, yellow storage, blue armed, red intrusion,
 *            purple sensor fault.
 *   Rhythm = how urgent: steady = settled; slow blink = the box is waiting for you
 *            (something to read and acknowledge with UP, or the lid to close);
 *            fast flash = act now (enter the code); double blink = the box cannot see.
 * The matrix follows the product mode, not the classifier's state, so its own light can
 * never feed back into the light sensor's next decision. Every rhythm is made of 100 ms
 * slots, the UI loop's tick, so blinks stay even. `matrix` on the console lists them all.
 */
enum { PAT_STEADY, PAT_SLOW, PAT_FAST, PAT_DOUBLE };
typedef enum {
    IND_OK, IND_NEW, IND_STORAGE, IND_STORAGE_NEW, IND_ARMING, IND_ARMED, IND_GRACE, IND_REMOVAL, IND_ALARM,
    IND_FAULT, IND_COUNT
} led_ind_t;
static const struct {
    const char *look, *meaning;
    uint8_t r, g, b, pat;
} led_ind[IND_COUNT] = {
    [IND_OK] = {"green, steady", "disarmed, nothing new", 0, LVL, 0, PAT_STEADY},
    [IND_NEW] = {"green, slow blink", "disarmed, something happened since your last check: read the LCD, press UP",
                 0, LVL, 0, PAT_SLOW},
    [IND_STORAGE] = {"yellow, steady", "storage warning: too humid or too hot right now (STORAGE screen)", LVL,
                     LVL * 2U / 3U, 0, PAT_STEADY},
    [IND_STORAGE_NEW] = {"yellow, slow blink", "storage warning, and something new to read: press UP", LVL,
                         LVL * 2U / 3U, 0, PAT_SLOW},
    [IND_ARMING] = {"blue, slow blink", "arming: close the lid within 30 s (UP cancels)", 0, 0, LVL, PAT_SLOW},
    [IND_ARMED] = {"blue, steady", "armed", 0, 0, LVL, PAT_STEADY},
    [IND_GRACE] = {"blue, fast flash", "lid opened while armed: enter the code within 15 s", 0, 0, LVL, PAT_FAST},
    [IND_REMOVAL] = {"red, slow blink", "armed box is being carried: enter the code", LVL, 0, 0, PAT_SLOW},
    [IND_ALARM] = {"red, fast flash", "alarm: enter the code", LVL, 0, 0, PAT_FAST},
    [IND_FAULT] = {"purple, double blink", "sensor fault: no decisions until it clears (LCD, diag)", LVL * 2U / 3U,
                   0, LVL, PAT_DOUBLE},
};
static volatile int8_t led_preview = -1; /* `matrix demo` / `matrix show`: indicator shown instead */
static volatile uint32_t led_preview_until;
static volatile int8_t led_now = IND_OK;

/* Highest priority first: what needs the owner most. */
static led_ind_t led_indicator(const product_t *p)
{
    if (p->mode == MODE_ALARM) return IND_ALARM;
    if (p->mode == MODE_GRACE) return IND_GRACE;
    if (p->state == PS_FAULT) return IND_FAULT;
    if (p->mode == MODE_ARMED) return p->alerting ? IND_REMOVAL : IND_ARMED;
    if (p->mode == MODE_ARMING) return IND_ARMING;
    if (p->storage_warn) return p->unread ? IND_STORAGE_NEW : IND_STORAGE;
    return p->unread ? IND_NEW : IND_OK;
}

static bool led_lit(uint8_t pat, uint32_t now)
{
    const uint32_t slot = now / TICK_MS; /* 100 ms */
    switch (pat) {
    case PAT_SLOW: return slot % 10U < 5U;                          /* 1 Hz: 0.5 s on, 0.5 s off */
    case PAT_FAST: return slot % 4U < 2U;                           /* 2.5 Hz: 0.2 s on, 0.2 s off */
    case PAT_DOUBLE: return slot % 10U == 0U || slot % 10U == 2U;   /* two 0.1 s blinks, then 0.7 s dark */
    default: return true;
    }
}

static void led_update(uint32_t now)
{
    led_ind_t ind = led_indicator(&prod);
    const int8_t pv = led_preview;
    if (pv >= 0) {
        if ((int32_t)(now - led_preview_until) < 0) ind = (led_ind_t)pv;
        else led_preview = -1;
    }
    led_now = (int8_t)ind;
    if (led_lit(led_ind[ind].pat, now)) led_set(led_ind[ind].r, led_ind[ind].g, led_ind[ind].b);
    else led_set(0, 0, 0);
}

static void save_config(void)
{
    cfg_rec_t c = {0};
    c.flags = prod.cfg.code_is_default ? 0U : 1U;
    c.code_salt = prod.cfg.code_salt;
    c.code_hash = prod.cfg.code_hash;
    memcpy(c.tilt_ref, tilt_ref, sizeof c.tilt_ref);
    c.t_offset_centi = (int16_t)prod.cfg.t_offset_centi;
    c.limit_rh_centi = (int16_t)prod.cfg.limit_rh_centi;
    c.limit_t_centi = (int16_t)prod.cfg.limit_t_centi;
    c.sustain_s = (uint16_t)(prod.cfg.sustain_ms / 1000U);
    eventlog_save_config(&c);
}

static void post_event(uint8_t type, int8_t a8, int16_t b16)
{
    ev_rec_t e = {0};
    e.type = type;
    e.a = a8;
    e.b = b16;
    e.up_ms = HAL_GetTick();
    e.state = prod.state;
    e.mode = (int8_t)prod.mode;
    if (have_valid) { /* what was sensed: the newest valid window (a faulty one has no features) */
        sensed_t s = sensed(&last_valid);
        e.v[0] = (int16_t)s.peak_mg;
        e.v[1] = (int16_t)(s.lux > INT16_MAX ? INT16_MAX : s.lux);
        e.v[2] = (int16_t)s.tilt_deg;
    }
    if (have_result) {
        e.conf = last.raw == KS_FAULT ? 0U : last.conf_pct;
        if (last.forced) e.flags |= EV_F_FORCED;
        if (type == EV_FAULT) e.b = last.fault;
    }
    ks_model_info_t mi;
    ks_model_info(&mi);
    if (mi.placeholder) e.flags |= EV_F_PLACEHOLDER;
    eventlog_post(&e);
}

static void describe(const prod_event_t *ev, uint32_t now)
{
    char t[12];
    snprintf(t, sizeof t, "%02lu:%02lu", (now / 60000U) % 60U, (now / 1000U) % 60U);
    rtc_time_t rt;
    if (rtc_is_set() && rtc_get(&rt)) snprintf(t, sizeof t, "%02u:%02u", rt.hour, rt.min);
    switch (ev->type) {
    case EV_STATE:
        if (prod.mode == MODE_DISARMED && ev->a == PS_ROUGH) set_action("%s Handle with care!", t);
        else if (ev->a != PS_IDLE) set_action("%s %s: logged", t, ks_state_names[ev->a]);
        break;
    case EV_GRACE: set_action("%s ARMED -> alarm in %ds", t, ev->b); break;
    case EV_ALARM: set_action("%s ALARM: %s while armed", t, ev->a == PROD_CAUSE_CODE ? "codes" : "opened"); break;
    case EV_ALERT: set_action("%s ALERT: carried (removal?)", t); break;
    case EV_ARMING: set_action("%s arming: close the lid", t); break;
    case EV_ARMED: set_action("%s armed", t); break;
    case EV_ARM_FAIL: set_action("%s not armed: %s", t, ev->a == PS_OPENED ? "lid open" : "fault"); break;
    case EV_ARM_CANCEL: set_action("%s arming cancelled", t); break;
    case EV_DISARMED: set_action("%s disarmed", t); break;
    case EV_WRONG_CODE: set_action("%s wrong code (%d)", t, ev->b); break;
    case EV_FAULT: set_action("%s SENSOR FAULT", t); break;
    case EV_FAULT_CLEAR: set_action("%s sensors OK again", t); break;
    case EV_STORAGE_WARN: set_action("%s storage: too %s", t, (ev->a & 1) ? "humid" : "warm"); break;
    case EV_CODE_SET: set_action("%s new code saved", t); break;
    case EV_CODE_FAIL: set_action("%s code not changed", t); break;
    case EV_ACK: set_action("%s acknowledged", t); break;
    default: break;
    }
}

static void apply(const prod_actions_t *a, uint32_t now)
{
    for (unsigned i = 0; i < a->n_ev; i++) {
        post_event(a->ev[i].type, a->ev[i].a, a->ev[i].b);
        describe(&a->ev[i], now);
    }
    if (a->stop_sound) buzzer_stop();
    if (a->sound != SND_NONE) play(a->sound);
    if (a->sound == SND_ALARM) next_alarm_ms = now + 1500U;
    if (a->sound == SND_ALERT) next_alert_ms = now + 2000U;
    if (a->show_summary) {
        summary_until = now + SUMMARY_MS;
        if (inference_trace()) console_printf("U,summary");
    }
    if (a->stop_sound && inference_trace()) console_printf("U,stop");
    if (a->save_config) save_config(); /* new code: salt mixed with RNG entropy in product.c */
    if (a->nav) {
        screen = (screen_t)((screen + SCR_COUNT + (unsigned)(a->nav > 0 ? 1 : SCR_COUNT - 1)) % SCR_COUNT);
        redraw_all = true;
    }
    /* code entry, arming, alarms and warnings are shown on the status screen only: go
     * there (ordinary state changes leave the page alone, e.g. while reading SENSORS) */
    bool urgent = product_code_entry_active(&prod) || prod.mode != MODE_DISARMED;
    for (unsigned i = 0; i < a->n_ev; i++) {
        const uint8_t t = a->ev[i].type;
        urgent |= t == EV_FAULT || t == EV_STORAGE_WARN || t == EV_ARM_FAIL || t == EV_CODE_FAIL;
    }
    if (screen != SCR_STATUS && urgent) {
        screen = SCR_STATUS;
        redraw_all = true;
    }
    if (a->calibrate) {
        if (have_result && last.raw == KS_IDLE && prod.state == PS_IDLE) {
            tilt_ref[0] = last.f[7];
            tilt_ref[1] = last.f[8];
            tilt_ref[2] = last.f[9];
            calibrated = true;
            save_config();
            post_event(EV_CALIBRATED, 0, 0);
            set_action("tilt reference set");
            play(SND_OK);
        } else {
            set_action("calibrate: box must be at rest");
            play(SND_ERROR);
        }
    }
    if (a->diag) {
        key_event_t e = {.key = (key_id_t)KEY_SHOW_DIAG, .type = KEY_EVT_PRESS, .tick_ms = now};
        (void)xQueueSend(key_q, &e, 0);
    }
    /* mode bits for other tasks */
    EventBits_t set = 0;
    if (prod.mode == MODE_ARMED || prod.mode == MODE_GRACE || prod.mode == MODE_ALARM) set |= ST_ARMED;
    if (prod.mode == MODE_ALARM) set |= ST_ALARM;
    if (prod.unread) set |= ST_UNREAD;
    if (prod.storage_warn) set |= ST_STORAGE_WARN;
    xEventGroupClearBits(ks_status, (ST_ARMED | ST_ALARM | ST_UNREAD | ST_STORAGE_WARN) & ~set);
    if (set) xEventGroupSetBits(ks_status, set);
}

/* repeating sounds while a mode lasts */
#define ALARM_PATTERN_MS 1300U /* play(): 4 x 250 ms beeps with 100 ms gaps */

static void sound_tick(uint32_t now)
{
    /* the last repeat must also end within PROD_ALARM_SOUND_MS (safety limit) */
    if (prod.mode == MODE_ALARM && now - prod.mode_since_ms + ALARM_PATTERN_MS <= PROD_ALARM_SOUND_MS &&
        (int32_t)(now - next_alarm_ms) >= 0) {
        play(SND_ALARM);
        next_alarm_ms = now + 1500U;
    } else if (prod.mode == MODE_GRACE && (int32_t)(now - next_tick_ms) >= 0) {
        play(SND_TICK);
        next_tick_ms = now + 1000U;
    } else if (prod.mode == MODE_ARMED && prod.alerting && (int32_t)(now - next_alert_ms) >= 0) {
        play(SND_ALERT);
        next_alert_ms = now + 2000U;
    }
}

/* ---- screens ----------------------------------------------------------------------- */

static uint16_t mode_color(prod_mode_t m)
{
    switch (m) {
    case MODE_ALARM: return COLOR_RED;
    case MODE_GRACE:
    case MODE_ARMING: return COLOR_ORANGE;
    case MODE_ARMED: return RGB565(140, 0, 0);
    default: return COLOR_BLUE;
    }
}

static void draw_header(uint32_t now)
{
    const uint16_t bg = mode_color(prod.mode);
    char m[16];
    uint32_t left = product_seconds_left(&prod, now);
    if (left) snprintf(m, sizeof m, "%s %2lus", prod_mode_names[prod.mode], left);
    else snprintf(m, sizeof m, "%s", prod_mode_names[prod.mode]);
    static uint16_t last_bg = 0xFFFF;
    if (bg != last_bg || redraw_all) {
        lcd_fill_rect(0, 0, LCD_W, 34, bg);
        lcd_text(4, 1, "KeepSafe", COLOR_WHITE, bg, 2);
        last_bg = bg;
    }
    char right[13];
    snprintf(right, sizeof right, "%12.12s", m);
    lcd_text(240 - 12 * 8 - 2, 9, right, COLOR_WHITE, bg, 1);
    char title[COLS + 1];
    char unread[16] = "";
    if (prod.unread) snprintf(unread, sizeof unread, "%u unread", prod.unread);
    snprintf(title, sizeof title, "%-7s %u/%u  %14s", screen_names[screen], screen + 1U, (unsigned)SCR_COUNT, unread);
    text_row(36, prod.unread ? COLOR_YELLOW : COLOR_GRAY, COLOR_BLACK, 1, COLS, "%s", title);
}

static void draw_state_rows(void)
{
    const int8_t st = prod.state;
    uint16_t fg = COLOR_WHITE;
    const char *name = ks_state_names[st];
    if (st == PS_STARTING && have_result && last.raw == KS_UNCERTAIN) name = "UNCERTAIN"; /* no decision yet */
    if (st == PS_FAULT) {
        fg = COLOR_RED;
        name = "SENSOR FAULT";
    } else if (st == PS_OPENED || st == PS_ROUGH) {
        fg = COLOR_YELLOW;
    } else if (st == PS_CARRIED) {
        fg = COLOR_CYAN;
    } else if (st == PS_IDLE) {
        fg = COLOR_GREEN;
    }
    text_row(ROW_Y(0), fg, COLOR_BLACK, 2, 15, "%s", name);
    if (!have_result) {
        line(2, COLOR_GRAY, "waiting for the first window");
        return;
    }
    if (st == PS_FAULT) {
        const uint8_t f = last.fault;
        line(2, COLOR_RED, "%s%s%s%s", (f & INF_FAULT_IMU_GAP) ? "IMU gap " : "", (f & INF_FAULT_IMU_STUCK) ? "IMU stuck " : "",
             (f & INF_FAULT_LIGHT) ? "LIGHT " : "", (f & INF_FAULT_NODATA) ? "IMU no data" : "");
        line(3, COLOR_WHITE, "gap %ums run %u light age %ums", last.max_gap_ms, last.stuck_run,
             last.light_age_max == WIN_AGE_NONE ? 9999U : last.light_age_max);
        line(4, COLOR_GRAY, "no prediction from this window");
        return;
    }
    const sensed_t s = sensed(&last);
    const char *raw = ks_state_names[last.raw];
    line(2, COLOR_WHITE, "conf %u%%  votes %u/%u  now %.9s", last.conf_pct, last.votes, INF_VOTE_N, raw);
    char pk[16];
    switch (st) {
    case PS_OPENED: line(3, COLOR_WHITE, "lid tilt %ld deg  light %ld lx", s.tilt_deg, s.lux); break;
    case PS_ROUGH: line(3, COLOR_WHITE, "peak %s g  rot %ld dps", fx(pk, 16, s.peak_mg, 1000, 2), s.rot_dps); break;
    case PS_CARRIED: line(3, COLOR_WHITE, "motion %ld mg  rot %ld dps", s.std_mg, s.rot_dps); break;
    default: line(3, COLOR_WHITE, "still: motion %ld mg, %ld lx", s.std_mg, s.lux); break;
    }
    line(4, COLOR_GRAY, "tilt %ld  pk %s g  prox %ld", s.tilt_deg, fx(pk, 16, s.peak_mg, 1000, 2), s.prox);
    line(5, COLOR_GRAY, "p I%3u C%3u O%3u R%3u %s", last.p_pm[0] / 10U, last.p_pm[1] / 10U, last.p_pm[2] / 10U,
         last.p_pm[3] / 10U, last.forced ? "FORCED" : (last.by_rule ? "RULE" : ""));
}

static void draw_status(uint32_t now)
{
    draw_state_rows();
    /* row 6: the decision and why */
    if (product_code_entry_active(&prod)) {
        const char *what = prod.code_step == CODE_NEW1 ? "new code" : prod.code_step == CODE_NEW2 ? "repeat" : "code";
        char stars[PROD_CODE_LEN * 2 + 1];
        for (unsigned i = 0; i < PROD_CODE_LEN; i++) {
            stars[2 * i] = i < prod.code_len ? '*' : '_';
            stars[2 * i + 1] = ' ';
        }
        stars[PROD_CODE_LEN * 2] = '\0';
        line(6, COLOR_CYAN, "%s: %s", what, stars);
    } else if (prod.mode == MODE_GRACE) {
        line(6, COLOR_ORANGE, "OPENED: code in %lus or ALARM", product_seconds_left(&prod, now));
    } else if (now < summary_until) {
        line(6, COLOR_CYAN, "since ack: %u event(s)%s", prod.unread, prod.storage_warn ? " +storage" : "");
    } else {
        line(6, COLOR_YELLOW, "%s", action);
    }
    /* row 7: alarm/hint line */
    if (prod.mode == MODE_ALARM) {
        line(7, COLOR_RED, "ALARM - enter the code");
    } else if (prod.mode == MODE_ARMED) {
        line(7, COLOR_GRAY, prod.alerting ? "box moving while armed!" : "armed: keys = code digits");
    } else if (prod.mode == MODE_ARMING) {
        line(7, COLOR_ORANGE, "close the lid; UP cancels");
    } else {
        line(7, COLOR_GRAY, "%s", "");
    }
    /* row 8: storage */
    char t[16], h[16];
    if (!prod.env_valid) {
        line(8, COLOR_RED, "ENV sensor: storage check off");
    } else if (prod.storage_warn) {
        line(8, COLOR_ORANGE, "TOO %s %luh%02lum %sC %s%%", (prod.storage_why & 1) ? "HUMID" : "WARM",
             prod.storage_over_s / 3600U, (prod.storage_over_s / 60U) % 60U, fx(t, 16, prod.t_centi, 100, 1),
             fx(h, 16, prod.rh_centi, 100, 1));
    } else {
        line(8, COLOR_WHITE, "storage ok %sC %s%%RH", fx(t, 16, prod.t_centi, 100, 1), fx(h, 16, prod.rh_centi, 100, 1));
    }
    /* row 9: standing warnings */
    ks_model_info_t mi;
    ks_model_info(&mi);
    if (mi.placeholder) line(9, COLOR_RED, "MODEL: PLACEHOLDER (untrained)");
    else if (prod.cfg.code_is_default) line(9, COLOR_ORANGE, "default code: hold RIGHT");
    else if (capture_active()) line(9, COLOR_RED, "capture running: sounds off");
    else line(9, COLOR_GRAY, "%s", "");
}

static void draw_events(void)
{
    ev_rec_t ev[10];
    unsigned n = eventlog_recent(ev, 10);
    for (unsigned i = 0; i < 10; i++) {
        if (i < n) {
            char buf[64];
            eventlog_format(&ev[i], buf, sizeof buf, true);
            line(i, ev[i].type == EV_ALARM || ev[i].type == EV_FAULT ? COLOR_RED : COLOR_WHITE, "%.30s", buf);
        } else {
            line(i, COLOR_GRAY, "%s", i == 0 && n == 0 ? "no events yet" : "");
        }
    }
}

static void draw_storage(void)
{
    char a[16], b[16], c[16];
    sensor_snapshot_t s;
    sensors_get(&s);
    line(0, health_color(s.env_health), "ENV %-6s %s", sensor_health_str(s.env_health), sensors_aht_variant());
    line(1, COLOR_WHITE, "now %sC %s%%RH", fx(a, 16, prod.t_centi, 100, 1), fx(b, 16, prod.rh_centi, 100, 1));
    line(2, COLOR_GRAY, "raw %sC  offset %sC", fx(a, 16, s.temp_centi, 100, 1),
         fx(b, 16, prod.cfg.t_offset_centi, 100, 1));
    line(3, COLOR_WHITE, "limit RH>=%ld%% or T>=%ldC", prod.cfg.limit_rh_centi / 100, prod.cfg.limit_t_centi / 100);
    line(4, COLOR_WHITE, "for %lu min: %s", prod.cfg.sustain_ms / 60000U,
         prod.storage_warn ? "WARNING" : (prod.env_over ? "over, timing" : "ok"));
    if (t_min != INT32_MAX)
        line(5, COLOR_GRAY, "since boot T %s..%s RH %ld..%ld", fx(a, 16, t_min, 100, 1), fx(b, 16, t_max, 100, 1),
             rh_min / 100, rh_max / 100);
    line(6, COLOR_GRAY, "every 10 min, newest first:");
    for (unsigned i = 0; i < 3; i++) {
        if (i < hist_n)
            line(7 + i, COLOR_WHITE, " %sC  %d%%RH", fx(c, 16, hist_t[i] * 10, 100, 1), hist_rh[i] / 10);
        else
            line(7 + i, COLOR_GRAY, "%s", "");
    }
}

static void draw_sensors(void)
{
    sensor_snapshot_t s;
    char a[3][16], w[3][16], t[16], h[16];
    sensors_get(&s);
    line(0, health_color(s.imu_health), "IMU   %-6s n=%lu err=%lu", sensor_health_str(s.imu_health), s.imu_samples,
         s.imu_errors);
    line(1, COLOR_WHITE, " a %s %s %s g", fx(a[0], 16, s.imu.ax * 1000 / ICM20608_ACCEL_LSB_PER_G, 1000, 2),
         fx(a[1], 16, s.imu.ay * 1000 / ICM20608_ACCEL_LSB_PER_G, 1000, 2),
         fx(a[2], 16, s.imu.az * 1000 / ICM20608_ACCEL_LSB_PER_G, 1000, 2));
    line(2, COLOR_WHITE, " w %s %s %s dps", fx(w[0], 16, s.imu.gx * 100 / ICM20608_GYRO_LSB_PER_DPS_X10, 10, 1),
         fx(w[1], 16, s.imu.gy * 100 / ICM20608_GYRO_LSB_PER_DPS_X10, 10, 1),
         fx(w[2], 16, s.imu.gz * 100 / ICM20608_GYRO_LSB_PER_DPS_X10, 10, 1));
    line(3, health_color(s.light_health), "LIGHT %-6s n=%lu err=%lu", sensor_health_str(s.light_health),
         s.light_samples, s.light_errors);
    line(4, COLOR_WHITE, " %lu.%02lu lx  ps %u  ir %u", s.lux_centi / 100U, s.lux_centi % 100U, s.light.ps, s.light.ir);
    line(5, health_color(s.env_health), "ENV   %-6s %s", sensor_health_str(s.env_health), sensors_aht_variant());
    line(6, COLOR_WHITE, " %s C  %s %%RH", fx(t, 16, s.temp_centi, 100, 2), fx(h, 16, s.rh_centi, 100, 2));
    line(7, COLOR_GRAY, "up %lu s  heap %u B", HAL_GetTick() / 1000U, (unsigned)xPortGetFreeHeapSize());
    char cap[COLS + 1];
    capture_status(cap, sizeof cap);
    line(8, COLOR_RED, "%s", cap);
    uint32_t left = 0;
    sensor_inject_t inj = sensors_injecting(&left);
    line(9, COLOR_RED, "%s", inj == INJECT_NONE ? "" : "FAULT INJECTION ACTIVE");
}

static void draw_footer(void)
{
    static const char *const hint[SCR_COUNT] = {
        "UP ack | hold UP arm | L/R", "L/R screens | UP ack", "L/R screens", "hold DOWN diag | L/R",
    };
    const char *h = (prod.mode == MODE_DISARMED) ? hint[screen] : "keys enter the code";
    text_row(222, COLOR_GRAY, COLOR_BLACK, 1, COLS, "%s", h);
}

static void draw(uint32_t now)
{
    if (redraw_all) lcd_fill_rect(0, 34, LCD_W, LCD_H - 34, COLOR_BLACK);
    draw_header(now);
    switch (screen) {
    case SCR_STATUS: draw_status(now); break;
    case SCR_EVENTS: draw_events(); break;
    case SCR_STORAGE: draw_storage(); break;
    default: draw_sensors(); break;
    }
    draw_footer();
    redraw_all = false;
}

/* ---- self-test and diagnostics page (M3) ------------------------------------------- */

static void self_test(void)
{
    static const struct { uint16_t color; const char *name; } bars[] = {
        {COLOR_RED, "red"}, {COLOR_GREEN, "green"}, {COLOR_BLUE, "blue"}, {COLOR_WHITE, "white"},
    };
    for (unsigned i = 0; i < sizeof bars / sizeof bars[0]; i++) {
        console_printf("selftest: LCD full %s", bars[i].name);
        lcd_fill(bars[i].color);
        vTaskDelay(pdMS_TO_TICKS(400));
    }
    console_printf("selftest: buzzer beep-beep (%u Hz)", BUZZER_TONE_HZ);
    static const uint16_t beep2[] = {100, 100, 100};
    buzzer_play(beep2, 3);
    static const struct { uint8_t r, g, b; const char *name; } m[] = {
        {LVL, 0, 0, "red"}, {0, LVL, 0, "green"}, {0, 0, LVL, "blue"},
    };
    for (unsigned i = 0; i < 3; i++) {
        console_printf("selftest: LED matrix all %s", m[i].name);
        ws2812_fill(m[i].r, m[i].g, m[i].b);
        ws2812_show();
        vTaskDelay(pdMS_TO_TICKS(500));
    }
    ws2812_fill(0, 0, 0);
    ws2812_show();
    console_printf("selftest: done");
}

static void show_diag(void)
{
    static const uint16_t colors[] = {[DIAG_PASS] = COLOR_GREEN, [DIAG_WARN] = COLOR_YELLOW,
                                      [DIAG_FAIL] = COLOR_RED, [DIAG_ABSENT] = COLOR_GRAY,
                                      [DIAG_UNTESTED] = COLOR_CYAN};
    lcd_fill(COLOR_BLACK);
    lcd_fill_rect(0, 0, LCD_W, 18, COLOR_BLUE);
    lcd_text(0, 1, " SELF-TEST  running...", COLOR_WHITE, COLOR_BLUE, 1);
    unsigned n = diag_run(diag_items);
    diag_print(diag_items, n);

    unsigned pass = 0;
    for (unsigned i = 0; i < n; i++) pass += diag_items[i].status == DIAG_PASS;
    char text[COLS + 1], title[COLS + 1];
    snprintf(text, sizeof text, " SELF-TEST  %u/%u PASS", pass, n);
    snprintf(title, sizeof title, "%-30s", text); /* pad over "running..." */
    lcd_text(0, 1, title, COLOR_WHITE, COLOR_BLUE, 1);
    for (unsigned i = 0; i < n && i < 13; i++) {
        char row[COLS + 1];
        snprintf(row, sizeof row, "%-9s %-8s", diag_items[i].name, diag_status_str(diag_items[i].status));
        lcd_text(0, (uint16_t)(20 + i * 16), row, colors[diag_items[i].status], COLOR_BLACK, 1);
    }
    if (n > 13) {
        char row[COLS + 1];
        snprintf(row, sizeof row, "+%u more on serial console", n - 13);
        lcd_text(0, 20 + 13 * 16, row, COLOR_GRAY, COLOR_BLACK, 1);
    }
    diag_mode = true;
}

/* ---- inputs ------------------------------------------------------------------------ */

static void on_key(const key_event_t *e, uint32_t now, prod_actions_t *a)
{
    console_printf("key %s %s (event t=%lu.%03lu s, held %lu ms)", key_name(e->key), key_evt_name(e->type),
                   e->tick_ms / 1000U, e->tick_ms % 1000U, e->held_ms);
    if (e->type == KEY_EVT_PRESS) {
        buzzer_beep(30); /* immediate input feedback */
        return;
    }
    const bool long_press = e->type == KEY_EVT_LONG;
    if (e->type == KEY_EVT_RELEASE && e->held_ms >= KEY_LONG_PRESS_MS) return; /* already handled as LONG */
    prod.entropy ^= rng_u32();
    product_on_key(&prod, (int)e->key, long_press, now, a);
}

static void on_result(const infer_result_t *r, uint32_t now, prod_actions_t *a)
{
    last = *r;
    have_result = true;
    if (r->raw != KS_FAULT) {
        last_valid = *r;
        have_valid = true;
    }
    product_on_state(&prod, r->state, now, a);
}

static void on_env(uint32_t now, prod_actions_t *a)
{
    sensor_snapshot_t s;
    sensors_get(&s);
    if (s.env_samples == env_samples_seen) return;
    env_samples_seen = s.env_samples;
    const bool valid = s.env_health == SENSOR_OK;
    product_on_env(&prod, valid, s.temp_centi, s.rh_centi, now, a);
    if (!valid) return;
    const int32_t t = prod.t_centi, rh = prod.rh_centi;
    if (t < t_min) t_min = t;
    if (t > t_max) t_max = t;
    if (rh < rh_min) rh_min = rh;
    if (rh > rh_max) rh_max = rh;
    if (hist_n == 0 || now - hist_last_ms >= 600000U) {
        memmove(&hist_t[1], &hist_t[0], sizeof hist_t - sizeof hist_t[0]);
        memmove(&hist_rh[1], &hist_rh[0], sizeof hist_rh - sizeof hist_rh[0]);
        hist_t[0] = (int16_t)(t / 10);
        hist_rh[0] = (int16_t)(rh / 10);
        if (hist_n < 6) hist_n++;
        hist_last_ms = now;
    }
}

static void on_command(const ui_cmd_t *c, uint32_t now, prod_actions_t *a)
{
    switch (c->kind) {
    case UICMD_ARM: product_service(&prod, true, now, a); break;
    case UICMD_DISARM: product_service(&prod, false, now, a); break;
    case UICMD_LIMITS:
        prod.cfg.limit_rh_centi = c->a;
        prod.cfg.limit_t_centi = c->b;
        prod.cfg.sustain_ms = (uint32_t)c->c * 1000U;
        prod.env_over = prod.storage_warn = false; /* re-evaluate from the next reading */
        save_config();
        break;
    case UICMD_OFFSET:
        prod.cfg.t_offset_centi = c->a;
        save_config();
        break;
    default: break;
    }
}

static void load_config(void)
{
    prod_config_t cfg = {
        .limit_rh_centi = 7000, .limit_t_centi = 3000, .sustain_ms = 600000U, .t_offset_centi = 0,
        .code_is_default = true,
    };
    cfg_rec_t c;
    if (eventlog_load_config(&c)) {
        cfg.code_salt = c.code_salt;
        cfg.code_hash = c.code_hash;
        cfg.code_is_default = !(c.flags & 1U);
        cfg.limit_rh_centi = c.limit_rh_centi;
        cfg.limit_t_centi = c.limit_t_centi;
        cfg.sustain_ms = c.sustain_s * 1000U;
        cfg.t_offset_centi = c.t_offset_centi;
        if (c.tilt_ref[0] || c.tilt_ref[1] || c.tilt_ref[2]) {
            memcpy(tilt_ref, c.tilt_ref, sizeof tilt_ref);
            calibrated = true;
        }
        console_printf("settings: loaded (%s code, RH >= %ld.%02ld %%, T >= %ld.%02ld C for %lu s, T offset %ld, "
                       "tilt ref %s)",
                       cfg.code_is_default ? "DEFAULT" : "owner", cfg.limit_rh_centi / 100, cfg.limit_rh_centi % 100,
                       cfg.limit_t_centi / 100, cfg.limit_t_centi % 100, cfg.sustain_ms / 1000U, cfg.t_offset_centi,
                       calibrated ? "set" : "default +Z");
    }
    if (cfg.code_is_default) {
        cfg.code_salt = rng_u32();
        cfg.code_hash = product_code_hash(cfg.code_salt, prod_default_code);
        console_printf("settings: factory code in use (UP UP DOWN DOWN): change it with a long RIGHT press");
    }
    product_init(&prod, &cfg, HAL_GetTick());
    prod.entropy = rng_u32();
}

static void ui_task(void *arg)
{
    (void)arg;
    lcd_id = lcd_init();
    console_printf("LCD: RDDID %02x %02x %02x -> %s", lcd_id.id[0], lcd_id.id[1], lcd_id.id[2],
                   lcd_id.ok ? "ST7789V3 ok" : "unexpected ID (check FSMC wiring/timing)");
    ws2812_init();
    console_printf("LED matrix: %u x WS2812 on PA7 (TIM3_CH2 + DMA1 Stream5)", WS2812_COUNT);
    buzzer_init();
    console_printf("buzzer: PB0 TIM8_CH2N %u Hz", BUZZER_TONE_HZ);
    keys_init(key_q);
    uint8_t idle = keys_idle_mask();
    console_printf("keys: idle level UP=%s DOWN=%s LEFT=%s RIGHT=%s (pressed = opposite)",
                   (idle & 1U) ? "high" : "low", (idle & 2U) ? "high" : "low", (idle & 4U) ? "high" : "low",
                   (idle & 8U) ? "high" : "low");

    self_test();
    /* T7: label the product honestly before it starts */
    lcd_fill(COLOR_BLACK);
    lcd_text(24, 40, "KeepSafe Box", COLOR_WHITE, COLOR_BLACK, 2);
    lcd_text(32, 96, "EXPERIMENTAL PROTOTYPE", COLOR_YELLOW, COLOR_BLACK, 1);
    lcd_text(4, 120, "not a security or medical", COLOR_WHITE, COLOR_BLACK, 1);
    lcd_text(4, 136, "device: awareness only", COLOR_WHITE, COLOR_BLACK, 1);
    lcd_text(4, 200, FW_VERSION, COLOR_GRAY, COLOR_BLACK, 1);
    vTaskDelay(pdMS_TO_TICKS(2000));
    load_config();
    post_event(EV_BOOT, 0, 0);
    xQueueReset(result_q); /* windows from the self-test time are stale */
    lcd_fill(COLOR_BLACK);
    redraw_all = true;
    uint32_t last_draw = 0;

    for (;;) {
        /* wake on the 100 ms grid, so the LED rhythms (led_lit) stay even */
        const uint32_t wait = TICK_MS - HAL_GetTick() % TICK_MS;
        QueueSetMemberHandle_t m = xQueueSelectFromSet(qset, pdMS_TO_TICKS(wait));
        const uint32_t now = HAL_GetTick();
        prod_actions_t a = {0};
        bool result_in = false;
        infer_result_t r;

        if (m == key_q) {
            key_event_t e;
            if (xQueueReceive(key_q, &e, 0) == pdPASS) {
                if (e.key == KEY_SHOW_DIAG) {
                    show_diag();
                    continue;
                }
                if (diag_mode) {
                    if (e.type == KEY_EVT_PRESS) { /* any key leaves the self-test page */
                        diag_mode = false;
                        buzzer_beep(40);
                        lcd_fill(COLOR_BLACK);
                        redraw_all = true;
                    }
                    continue;
                }
                on_key(&e, now, &a);
            }
        } else if (m == result_q) {
            if (xQueueReceive(result_q, &r, 0) == pdPASS) {
                on_result(&r, now, &a);
                result_in = true;
            }
        } else if (m == cmd_q) {
            ui_cmd_t c;
            if (xQueueReceive(cmd_q, &c, 0) == pdPASS) on_command(&c, now, &a);
        }
        on_env(now, &a);
        product_tick(&prod, now, &a);
        apply(&a, now);
        sound_tick(now);
        taskENTER_CRITICAL();
        prod_copy = prod;
        taskEXIT_CRITICAL();
        if (diag_mode) continue;

        led_update(now);
        if (result_in && screen == SCR_STATUS) {
            draw_header(now);
            draw_state_rows();
        }
        if (result_in) { /* LED frame started + LCD state rows redrawn (status screen) */
            uint32_t us = inference_note_response(&r, cycles_now());
            if (inference_trace()) console_printf("A,%lu,%lu,%s", r.n, us, screen_names[screen]);
        }
        if (result_in || a.n_ev || a.nav || now - last_draw >= REFRESH_MS || redraw_all) {
            draw(now);
            last_draw = now;
        }
    }
}

/* ---- API ------------------------------------------------------------------------- */

const lcd_info_t *ui_lcd_info(void)
{
    return &lcd_id;
}

void ui_show_diag(void)
{
    key_event_t e = {.key = (key_id_t)KEY_SHOW_DIAG, .type = KEY_EVT_PRESS, .tick_ms = HAL_GetTick()};
    (void)xQueueSend(key_q, &e, 0);
}

bool ui_command(const ui_cmd_t *c)
{
    return cmd_q != NULL && xQueueSend(cmd_q, c, pdMS_TO_TICKS(100)) == pdPASS;
}

void ui_product_snapshot(product_t *out)
{
    taskENTER_CRITICAL();
    *out = prod_copy;
    taskEXIT_CRITICAL();
}

unsigned ui_matrix_count(void)
{
    return IND_COUNT;
}

bool ui_matrix_info(unsigned i, const char **look, const char **meaning)
{
    if (i >= IND_COUNT) return false;
    *look = led_ind[i].look;
    *meaning = led_ind[i].meaning;
    return true;
}

unsigned ui_matrix_now(void)
{
    return (unsigned)led_now;
}

void ui_matrix_preview(int i, uint32_t ms)
{
    taskENTER_CRITICAL();
    led_preview_until = HAL_GetTick() + ms;
    led_preview = (int8_t)((i >= 0 && i < (int)IND_COUNT) ? i : -1);
    taskEXIT_CRITICAL();
}

void ui_start(void)
{
    key_q = xQueueCreate(8, sizeof(key_event_t));
    cmd_q = xQueueCreate(4, sizeof(ui_cmd_t));
    result_q = inference_results();
    configASSERT(key_q != NULL && cmd_q != NULL && result_q != NULL);
    qset = xQueueCreateSet(8 + 4 + 4);
    configASSERT(qset != NULL);
    xQueueAddToSet(key_q, qset);
    xQueueAddToSet(cmd_q, qset);
    xQueueAddToSet(result_q, qset);
    BaseType_t ok = xTaskCreate(ui_task, "ui", 1024, NULL, 2, NULL);
    configASSERT(ok == pdPASS);
}
