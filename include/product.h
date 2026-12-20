/*
 * KeepSafe Box decision logic (docs/01-concept.md section 5.1 and 5.2).
 *
 * Plain C with no RTOS or hardware calls, so the same file is compiled on the host
 * and unit-tested (test/host/test_product.c). The UI task owns the one instance,
 * feeds it classifier states, keys, environment readings and time, and carries out
 * the actions it returns (log, sound, screen).
 */
#ifndef PRODUCT_H
#define PRODUCT_H

#include <stdbool.h>
#include <stdint.h>

/* keys, in the order of drivers/keys.h */
enum { PK_UP, PK_DOWN, PK_LEFT, PK_RIGHT };

/* classifier states, in the order of model.h / inference.h */
enum { PS_IDLE, PS_CARRIED, PS_OPENED, PS_ROUGH, PS_UNCERTAIN, PS_FAULT, PS_STARTING };
#define PROD_CAUSE_CODE 7 /* alarm cause: too many wrong codes */

typedef enum { MODE_DISARMED, MODE_ARMING, MODE_ARMED, MODE_GRACE, MODE_ALARM, MODE_COUNT } prod_mode_t;

typedef enum {
    EV_BOOT, EV_STATE, EV_ARMING, EV_ARM_CANCEL, EV_ARM_FAIL, EV_ARMED, EV_GRACE, EV_ALARM, EV_ALERT,
    EV_DISARMED, EV_WRONG_CODE, EV_ACK, EV_FAULT, EV_FAULT_CLEAR, EV_STORAGE_WARN, EV_STORAGE_OK,
    EV_CODE_SET, EV_CODE_FAIL, EV_CALIBRATED, EV_SERVICE, EV_ENV_FAULT, EV_COUNT
} prod_ev_t;

typedef enum {
    SND_NONE, SND_CARE, SND_ALERT, SND_ALARM, SND_FAULT, SND_REMINDER, SND_OK, SND_ERROR, SND_ARMING,
    SND_ARMED, SND_TICK, SND_COUNT
} prod_sound_t;

/* Fixed timings from the concept */
#define PROD_ARM_EXIT_MS      30000U  /* close the lid within 30 s of arming */
#define PROD_GRACE_MS         15000U  /* OPENED while armed: time to enter the code */
#define PROD_ALARM_SOUND_MS   30000U  /* then the alarm goes silent, LED keeps flashing (concept 10: safety) */
#define PROD_CODE_TIMEOUT_MS  5000U   /* code digits forgotten after 5 s without a key */
#define PROD_CODE_LEN         4U
#define PROD_MAX_WRONG        3U      /* wrong codes in a row while armed -> alarm */
#define PROD_REMINDER_MS      600000U /* storage reminder chirp every 10 min while disarmed */
#define PROD_ENV_STALE_MS     15000U
#define PROD_RH_HYST_CENTI    200     /* clears 2 %RH below the limit */
#define PROD_T_HYST_CENTI     50      /* clears 0.5 C below the limit */

typedef struct {
    uint32_t code_salt, code_hash;
    bool code_is_default;
    int32_t limit_rh_centi, limit_t_centi; /* storage rule */
    uint32_t sustain_ms;
    int32_t t_offset_centi;                /* added to the AHT reading (self-heating correction) */
} prod_config_t;

#define PROD_MAX_EVENTS 4
typedef struct {
    uint8_t type;   /* prod_ev_t */
    int8_t a;       /* type-specific: state, mode, cause */
    int16_t b;      /* type-specific: value */
} prod_event_t;

typedef struct {
    prod_event_t ev[PROD_MAX_EVENTS];
    uint8_t n_ev;
    uint8_t sound;       /* prod_sound_t to start now */
    bool stop_sound;     /* silence whatever is playing */
    bool show_summary;   /* OPENED while disarmed: show what happened since the last ack */
    bool save_config;    /* code changed: persist cfg */
    int8_t nav;          /* -1 / +1: previous / next screen */
    bool diag, calibrate;
} prod_actions_t;

typedef enum { CODE_IDLE, CODE_ENTER, CODE_NEW1, CODE_NEW2 } code_step_t;

typedef struct {
    prod_config_t cfg;
    prod_mode_t mode;
    uint32_t mode_since_ms, deadline_ms;
    int8_t state, cause;         /* voted classifier state; what triggered GRACE/ALARM */
    uint32_t state_since_ms;
    bool alerting;               /* CARRIED while armed */
    uint16_t unread;
    /* code entry */
    code_step_t code_step;
    uint8_t code[PROD_CODE_LEN], code_new[PROD_CODE_LEN], code_len;
    uint32_t code_last_ms;
    uint8_t wrong;
    /* storage rule */
    bool env_valid, env_over, storage_warn, reminder_muted;
    uint32_t env_ms, env_over_since_ms, last_reminder_ms, storage_over_s;
    int32_t t_centi, rh_centi;   /* last valid reading, offset applied */
    uint8_t storage_why;         /* bit0 RH, bit1 temperature */
    uint32_t entropy;            /* set by the caller from the hardware RNG: salt for a new code */
} product_t;

void product_init(product_t *p, const prod_config_t *cfg, uint32_t now);
/* The voted classifier state (PS_*). Call on every result; only changes act. */
void product_on_state(product_t *p, int8_t state, uint32_t now, prod_actions_t *a);
/* A key press: short (released before the long-press time) or long. */
void product_on_key(product_t *p, int key, bool long_press, uint32_t now, prod_actions_t *a);
void product_on_env(product_t *p, bool valid, int32_t t_centi, int32_t rh_centi, uint32_t now, prod_actions_t *a);
void product_tick(product_t *p, uint32_t now, prod_actions_t *a);
/* Service console: arm now (same exit delay) or disarm without the code (logged). */
void product_service(product_t *p, bool arm, uint32_t now, prod_actions_t *a);

uint32_t product_code_hash(uint32_t salt, const uint8_t code[PROD_CODE_LEN]);
/* Seconds left in the current timed mode (ARMING, GRACE), 0 otherwise. */
uint32_t product_seconds_left(const product_t *p, uint32_t now);
bool product_code_entry_active(const product_t *p);

extern const char *const prod_mode_names[MODE_COUNT];
extern const char *const prod_ev_names[EV_COUNT];
extern const uint8_t prod_default_code[PROD_CODE_LEN];

#endif /* PRODUCT_H */
