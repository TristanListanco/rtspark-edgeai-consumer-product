/*
 *  Task    Prio  Stack (words)  Activation       Communication
 *  logger  1     512            log queue item   log_q (from UI/product) -> W25Q64 (SPI2 mutex in the driver)
 *
 * RTC-timestamped event log in the SPI NOR flash, independent of the microSD card.
 * Layout in the top 1 MB of the W25Q64 (the last sector stays free for `flash test`):
 *   0x700000-0x7EFFFF  event ring: 240 sectors x 128 records of 32 B (30,720 events);
 *                      the oldest sector is erased when the ring wraps
 *   0x7F0000-0x7F1FFF  settings: two sectors of 64-byte records, newest valid one wins
 * Every record carries a CRC-16, so a write cut short by power loss is skipped at boot.
 * If the flash is missing, events still go to the console and the RAM history.
 */
#ifndef EVENTLOG_H
#define EVENTLOG_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define EV_MAGIC  0x4B53U /* "KS" */
#define CFG_MAGIC 0x4B43U /* "KC" */
#define CFG_VERSION 1U

#define EV_F_PLACEHOLDER 0x01U /* the model was the untrained placeholder */
#define EV_F_FORCED      0x02U /* the classifier output came from `infer force` */
#define EV_F_RTC_UNSET   0x04U /* the RTC had not been set: rtc field invalid */

typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t type;      /* prod_ev_t */
    int8_t a;
    uint32_t seq;
    uint32_t rtc;      /* seconds since 1970-01-01 (RTC local time) */
    uint32_t up_ms;    /* uptime when the event happened */
    int16_t b;
    int8_t state, mode;
    uint8_t conf, flags;
    int16_t v[3];      /* what was sensed: peak |a| mg, light lux, lid tilt deg */
    uint16_t reserved;
    uint16_t crc;
} ev_rec_t;

typedef struct __attribute__((packed)) {
    uint16_t magic;
    uint8_t version, flags;  /* flags bit0: code set by the owner */
    uint32_t seq;
    uint32_t code_salt, code_hash;
    int16_t tilt_ref[3];     /* mean accelerometer (LSB) with the box closed at rest */
    int16_t t_offset_centi;
    int16_t limit_rh_centi, limit_t_centi;
    uint16_t sustain_s;
    uint8_t reserved[32];
    uint16_t crc;
} cfg_rec_t;

_Static_assert(sizeof(ev_rec_t) == 32, "event record must be 32 bytes (8 per flash page)");
_Static_assert(sizeof(cfg_rec_t) == 64, "settings record must be 64 bytes");

/* Init task, before the scheduler-dependent users start: scans the flash. */
void eventlog_init(void);
void eventlog_start(void);
/* Queue an event (never blocks). Fills magic, seq, rtc and crc; caller sets up_ms. */
bool eventlog_post(const ev_rec_t *e);
bool eventlog_load_config(cfg_rec_t *out);
bool eventlog_save_config(const cfg_rec_t *c);
/* Newest first, from the RAM history (last 16). */
unsigned eventlog_recent(ev_rec_t *out, unsigned max);
/* CLI: newest n events read back from flash. */
void eventlog_print(unsigned n);
void eventlog_print_info(void);
/* "2026-12-20 14:02:11 STATE OPENED armed conf 93 ..." (long) or "14:02 OPENED armed" (short) */
void eventlog_format(const ev_rec_t *e, char *buf, size_t size, bool brief);
void eventlog_time(const ev_rec_t *e, char *buf, size_t size, bool brief);
uint16_t eventlog_crc16(const void *data, size_t len);

#endif /* EVENTLOG_H */
