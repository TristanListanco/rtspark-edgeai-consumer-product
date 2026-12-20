#include "eventlog.h"

#include <stdio.h>
#include <string.h>

#include "FreeRTOS.h"
#include "console.h"
#include "drivers/rtc.h"
#include "drivers/spi_flash.h"
#include "inference.h"
#include "product.h"
#include "queue.h"
#include "stm32f4xx_hal.h"
#include "task.h"

#define RING_BASE    0x700000UL
#define RING_SECTORS 240U
#define RING_SIZE    (RING_SECTORS * FLASH_SECTOR_SIZE)
#define REC_PER_SEC  (FLASH_SECTOR_SIZE / sizeof(ev_rec_t))
#define CFG_BASE     0x7F0000UL
#define CFG_PER_SEC  (FLASH_SECTOR_SIZE / sizeof(cfg_rec_t))
#define HISTORY      16U

typedef struct {
    uint8_t kind; /* 0 event, 1 settings */
    union {
        ev_rec_t ev;
        cfg_rec_t cfg;
    } u;
} log_msg_t;

static QueueHandle_t log_q;
static bool flash_ok;
static uint32_t head;           /* next write offset in the ring */
static uint32_t next_seq = 1;
static uint32_t cfg_next_off;   /* next settings slot (0..2 sectors) */
static uint32_t cfg_seq;
static uint32_t n_written, n_write_errors, n_dropped, n_erases;
static ev_rec_t history[HISTORY];
static unsigned hist_n;

uint16_t eventlog_crc16(const void *data, size_t len)
{
    const uint8_t *p = data;
    uint16_t crc = 0xFFFFU; /* CRC-16/CCITT-FALSE */
    while (len--) {
        crc ^= (uint16_t)(*p++ << 8);
        for (int i = 0; i < 8; i++) crc = (crc & 0x8000U) ? (uint16_t)((crc << 1) ^ 0x1021U) : (uint16_t)(crc << 1);
    }
    return crc;
}

static bool ev_valid(const ev_rec_t *e)
{
    return e->magic == EV_MAGIC && e->crc == eventlog_crc16(e, offsetof(ev_rec_t, crc));
}

static bool cfg_valid(const cfg_rec_t *c)
{
    return c->magic == CFG_MAGIC && c->version == CFG_VERSION && c->crc == eventlog_crc16(c, offsetof(cfg_rec_t, crc));
}

static bool blank(const void *data, size_t len)
{
    const uint8_t *p = data;
    for (size_t i = 0; i < len; i++)
        if (p[i] != 0xFFU) return false;
    return true;
}

/* ---- time ------------------------------------------------------------------------ */

static uint32_t days_from_civil(int y, unsigned m, unsigned d)
{
    y -= m <= 2;
    const int era = y / 400;
    const unsigned yoe = (unsigned)(y - era * 400);
    const unsigned doy = (153U * (m > 2 ? m - 3 : m + 9) + 2U) / 5U + d - 1U;
    const unsigned doe = yoe * 365U + yoe / 4U - yoe / 100U + doy;
    return (uint32_t)(era * 146097 + (int)doe - 719468);
}

static void civil_from_days(uint32_t z, int *y, unsigned *m, unsigned *d)
{
    z += 719468U;
    const uint32_t era = z / 146097U;
    const unsigned doe = (unsigned)(z - era * 146097U);
    const unsigned yoe = (doe - doe / 1460U + doe / 36524U - doe / 146096U) / 365U;
    const unsigned doy = doe - (365U * yoe + yoe / 4U - yoe / 100U);
    const unsigned mp = (5U * doy + 2U) / 153U;
    *d = doy - (153U * mp + 2U) / 5U + 1U;
    *m = mp < 10U ? mp + 3U : mp - 9U;
    *y = (int)(yoe + era * 400U) + (*m <= 2U);
}

static bool rtc_epoch(uint32_t *out)
{
    rtc_time_t t;
    if (!rtc_is_set() || !rtc_get(&t)) return false;
    *out = days_from_civil(t.year, t.month, t.day) * 86400U + t.hour * 3600U + t.min * 60U + t.sec;
    return true;
}

void eventlog_time(const ev_rec_t *e, char *buf, size_t size, bool brief)
{
    if (e->flags & EV_F_RTC_UNSET) {
        snprintf(buf, size, "up %lu.%03lus", e->up_ms / 1000U, e->up_ms % 1000U);
        return;
    }
    int y;
    unsigned mo, d;
    civil_from_days(e->rtc / 86400U, &y, &mo, &d);
    const uint32_t s = e->rtc % 86400U;
    if (brief)
        snprintf(buf, size, "%02lu:%02lu:%02lu", s / 3600U, (s / 60U) % 60U, s % 60U);
    else
        snprintf(buf, size, "%04d-%02u-%02u %02lu:%02lu:%02lu", y, mo, d, s / 3600U, (s / 60U) % 60U, s % 60U);
}

static const char *state_name(int s)
{
    if (s == PROD_CAUSE_CODE) return "WRONG CODES";
    return (s >= 0 && s < KS_N_STATES) ? ks_state_names[s] : "?";
}

static const char *mode_name(int m)
{
    return (m >= 0 && m < MODE_COUNT) ? prod_mode_names[m] : "?";
}

void eventlog_format(const ev_rec_t *e, char *buf, size_t size, bool brief)
{
    char what[48];
    switch (e->type) {
    case EV_STATE: snprintf(what, sizeof what, "%s %s", state_name(e->a), brief ? "" : mode_name(e->b)); break;
    case EV_ARMING: snprintf(what, sizeof what, "ARMING %ds", e->a); break;
    case EV_ARM_FAIL: snprintf(what, sizeof what, "ARM FAIL %s", e->a == PS_OPENED ? "lid open" : "fault"); break;
    case EV_GRACE: snprintf(what, sizeof what, "%s armed %ds", state_name(e->a), e->b); break;
    case EV_ALARM: snprintf(what, sizeof what, "ALARM %s", state_name(e->a)); break;
    case EV_ALERT: snprintf(what, sizeof what, "ALERT removal?"); break;
    case EV_DISARMED: snprintf(what, sizeof what, "DISARMED from %s", mode_name(e->a)); break;
    case EV_WRONG_CODE: snprintf(what, sizeof what, "WRONG CODE x%d", e->b); break;
    case EV_ACK: snprintf(what, sizeof what, "ACK %d unread", e->b); break;
    case EV_FAULT: snprintf(what, sizeof what, "SENSOR FAULT %02x", (unsigned)e->b); break;
    case EV_FAULT_CLEAR: snprintf(what, sizeof what, "FAULT CLEARED"); break;
    case EV_STORAGE_WARN:
        snprintf(what, sizeof what, "STORAGE %s %d.%d", (e->a & 1) ? "RH" : "TEMP", e->b / 10, e->b % 10);
        break;
    case EV_STORAGE_OK: snprintf(what, sizeof what, "STORAGE OK after %d min", e->b); break;
    case EV_CODE_FAIL: snprintf(what, sizeof what, "CODE NOT SET (%s)", e->a ? "timeout" : "mismatch"); break;
    case EV_ENV_FAULT: snprintf(what, sizeof what, "ENV FAULT (%s)", e->a ? "stale" : "invalid"); break;
    default: snprintf(what, sizeof what, "%s", e->type < EV_COUNT ? prod_ev_names[e->type] : "?"); break;
    }
    char when[24];
    eventlog_time(e, when, sizeof when, brief);
    if (brief) {
        snprintf(buf, size, "%s %s", when, what);
        return;
    }
    snprintf(buf, size, "#%lu %s %s | %s %s conf %u | peak %d mg, %d lx, tilt %d deg%s%s", e->seq, when, what,
             mode_name(e->mode), state_name(e->state), e->conf, e->v[0], e->v[1], e->v[2],
             (e->flags & EV_F_PLACEHOLDER) ? " | placeholder model" : "", (e->flags & EV_F_FORCED) ? " | forced" : "");
}

/* ---- flash ----------------------------------------------------------------------- */

static bool read_ev(uint32_t off, ev_rec_t *e)
{
    return flash_read(RING_BASE + off, (uint8_t *)e, sizeof *e) && ev_valid(e);
}

static void remember(const ev_rec_t *e)
{
    taskENTER_CRITICAL();
    memmove(&history[1], &history[0], (HISTORY - 1U) * sizeof history[0]);
    history[0] = *e;
    if (hist_n < HISTORY) hist_n++;
    taskEXIT_CRITICAL();
}

static void scan_ring(void)
{
    uint32_t best_seq = 0, best_sector = 0;
    unsigned used = 0, foreign = 0;
    for (unsigned s = 0; s < RING_SECTORS; s++) {
        ev_rec_t e;
        if (read_ev(s * FLASH_SECTOR_SIZE, &e)) {
            used++;
            if (e.seq > best_seq) {
                best_seq = e.seq;
                best_sector = s;
            }
        } else if (!blank(&e, sizeof e)) {
            foreign++;
        }
    }
    if (best_seq == 0) {
        head = 0;
        next_seq = 1;
        console_printf("event log: empty (%u of %u ring sectors hold other data and will be erased on use)", foreign,
                       RING_SECTORS);
        return;
    }
    uint32_t off = best_sector * FLASH_SECTOR_SIZE, seq = best_seq;
    for (unsigned i = 1; i < REC_PER_SEC; i++) {
        ev_rec_t e;
        if (!read_ev(off + i * sizeof e, &e) || e.seq != seq + 1U) break;
        seq = e.seq;
        head = off + i * sizeof e;
    }
    if (seq == best_seq) head = off;
    head += sizeof(ev_rec_t);
    /* skip a slot left half-written by a power cut: it cannot be programmed again */
    while (head % FLASH_SECTOR_SIZE != 0U) {
        uint8_t raw[sizeof(ev_rec_t)];
        if (flash_read(RING_BASE + head, raw, sizeof raw) && blank(raw, sizeof raw)) break;
        head += sizeof(ev_rec_t);
    }
    head %= RING_SIZE;
    next_seq = seq + 1U;
    console_printf("event log: %u sectors in use, newest #%lu, next write at 0x%06lx", used, seq, RING_BASE + head);
}

static void load_history(void)
{
    uint32_t off = head;
    uint32_t expect = next_seq;
    for (unsigned i = 0; i < HISTORY; i++) {
        off = (off + RING_SIZE - sizeof(ev_rec_t)) % RING_SIZE;
        ev_rec_t e;
        if (!read_ev(off, &e) || e.seq != expect - 1U) break;
        expect = e.seq;
        history[hist_n++] = e;
    }
}

static bool write_ev(ev_rec_t *e)
{
    if (head % FLASH_SECTOR_SIZE == 0U) { /* entering a sector: erase it (drops the oldest events) */
        if (!flash_erase_sector(RING_BASE + head)) return false;
        n_erases++;
    }
    if (!flash_program(RING_BASE + head, (const uint8_t *)e, sizeof *e)) return false;
    ev_rec_t back;
    bool ok = read_ev(head, &back) && back.seq == e->seq;
    head = (head + sizeof *e) % RING_SIZE;
    return ok;
}

bool eventlog_load_config(cfg_rec_t *out)
{
    if (!flash_ok) return false;
    bool found = false;
    uint32_t best = 0, best_off = 0;
    for (uint32_t off = 0; off < 2U * FLASH_SECTOR_SIZE; off += sizeof(cfg_rec_t)) {
        cfg_rec_t c;
        if (flash_read(CFG_BASE + off, (uint8_t *)&c, sizeof c) && cfg_valid(&c) && (!found || c.seq > best)) {
            found = true;
            best = c.seq;
            best_off = off;
            *out = c;
        }
    }
    cfg_seq = found ? best : 0;
    cfg_next_off = found ? (best_off + sizeof(cfg_rec_t)) % (2U * FLASH_SECTOR_SIZE) : 0;
    return found;
}

static bool write_cfg(cfg_rec_t *c)
{
    c->magic = CFG_MAGIC;
    c->version = CFG_VERSION;
    c->seq = ++cfg_seq;
    c->crc = eventlog_crc16(c, offsetof(cfg_rec_t, crc));
    if (cfg_next_off % FLASH_SECTOR_SIZE == 0U && !flash_erase_sector(CFG_BASE + cfg_next_off)) return false;
    bool ok = flash_program(CFG_BASE + cfg_next_off, (const uint8_t *)c, sizeof *c);
    cfg_rec_t back;
    ok = ok && flash_read(CFG_BASE + cfg_next_off, (uint8_t *)&back, sizeof back) && cfg_valid(&back) &&
         back.seq == c->seq;
    cfg_next_off = (cfg_next_off + sizeof *c) % (2U * FLASH_SECTOR_SIZE);
    return ok;
}

/* ---- task ------------------------------------------------------------------------ */

static void logger_task(void *arg)
{
    (void)arg;
    log_msg_t m;
    for (;;) {
        xQueueReceive(log_q, &m, portMAX_DELAY);
        if (m.kind == 1) {
            bool ok = flash_ok && write_cfg(&m.u.cfg);
            console_printf("settings: %s (#%lu)", ok ? "saved to flash" : "NOT saved (flash error/missing)", cfg_seq);
            continue;
        }
        ev_rec_t *e = &m.u.ev;
        e->magic = EV_MAGIC;
        e->seq = next_seq++;
        uint32_t now_s;
        if (rtc_epoch(&now_s)) {
            e->rtc = now_s - (HAL_GetTick() - e->up_ms) / 1000U; /* back to when it happened */
        } else {
            e->rtc = 0;
            e->flags |= EV_F_RTC_UNSET;
        }
        e->crc = eventlog_crc16(e, offsetof(ev_rec_t, crc));
        remember(e);
        bool ok = false;
        if (flash_ok) {
            ok = write_ev(e);
            if (ok) n_written++;
            else n_write_errors++;
        }
        char line[160];
        eventlog_format(e, line, sizeof line, false);
        console_printf("event: %s %s%s", e->type < EV_COUNT ? prod_ev_names[e->type] : "?", line,
                       flash_ok ? (ok ? "" : " [FLASH WRITE FAILED]") : " [no flash: RAM only]");
    }
}

bool eventlog_post(const ev_rec_t *e)
{
    log_msg_t m = {.kind = 0};
    m.u.ev = *e;
    if (log_q != NULL && xQueueSend(log_q, &m, 0) == pdPASS) return true;
    n_dropped++;
    return false;
}

bool eventlog_save_config(const cfg_rec_t *c)
{
    log_msg_t m = {.kind = 1};
    m.u.cfg = *c;
    return log_q != NULL && xQueueSend(log_q, &m, 0) == pdPASS;
}

unsigned eventlog_recent(ev_rec_t *out, unsigned max)
{
    taskENTER_CRITICAL();
    unsigned n = hist_n < max ? hist_n : max;
    memcpy(out, history, n * sizeof history[0]);
    taskEXIT_CRITICAL();
    return n;
}

void eventlog_print(unsigned n)
{
    if (!flash_ok) {
        console_printf("event log: no flash; RAM history only");
    }
    uint32_t off = head, expect = next_seq;
    unsigned shown = 0;
    for (; shown < n; shown++) {
        ev_rec_t e;
        if (flash_ok) {
            off = (off + RING_SIZE - sizeof e) % RING_SIZE;
            if (!read_ev(off, &e) || e.seq != expect - 1U) break;
        } else {
            if (shown >= hist_n) break;
            e = history[shown];
        }
        expect = e.seq;
        char line[160];
        eventlog_format(&e, line, sizeof line, false);
        console_printf("  %s", line);
    }
    console_printf("event log: %u shown (newest first)", shown);
}

void eventlog_print_info(void)
{
    console_printf("event log: %s; next #%lu at 0x%06lx; ring %u sectors (%u events); since boot %lu written, "
                   "%lu write errors, %lu dropped (queue full), %lu sector erases; settings #%lu",
                   flash_ok ? "SPI flash" : "NO FLASH (RAM only)", next_seq, RING_BASE + head, RING_SECTORS,
                   (unsigned)(RING_SECTORS * REC_PER_SEC), n_written, n_write_errors, n_dropped, n_erases, cfg_seq);
}

void eventlog_init(void)
{
    const flash_info_t *fi = flash_info();
    flash_ok = fi != NULL && fi->ok && fi->size >= 8U * 1024U * 1024U;
    if (!flash_ok) {
        console_printf("event log: SPI flash missing or too small: events go to the console and RAM only");
        return;
    }
    scan_ring();
    load_history();
}

void eventlog_start(void)
{
    log_q = xQueueCreate(16, sizeof(log_msg_t));
    configASSERT(log_q != NULL);
    BaseType_t ok = xTaskCreate(logger_task, "logger", 512, NULL, 1, NULL);
    configASSERT(ok == pdPASS);
}
