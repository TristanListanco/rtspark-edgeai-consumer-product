#include "product.h"

#include <string.h>

const char *const prod_mode_names[MODE_COUNT] = {"DISARMED", "ARMING", "ARMED", "GRACE", "ALARM"};
const char *const prod_ev_names[EV_COUNT] = {
    "BOOT", "STATE", "ARMING", "ARM_CANCEL", "ARM_FAIL", "ARMED", "GRACE", "ALARM", "ALERT", "DISARMED",
    "WRONG_CODE", "ACK", "FAULT", "FAULT_CLEAR", "STORAGE_WARN", "STORAGE_OK", "CODE_SET", "CODE_FAIL",
    "CALIBRATED", "SERVICE", "ENV_FAULT",
};
/* Factory code UP UP DOWN DOWN until the owner sets one (shown as a warning on the LCD) */
const uint8_t prod_default_code[PROD_CODE_LEN] = {PK_UP, PK_UP, PK_DOWN, PK_DOWN};

static void emit(prod_actions_t *a, prod_ev_t type, int a8, int b16)
{
    if (a->n_ev < PROD_MAX_EVENTS) a->ev[a->n_ev++] = (prod_event_t){(uint8_t)type, (int8_t)a8, (int16_t)b16};
}

static void sound(prod_actions_t *a, prod_sound_t s)
{
    /* one sound per step: the more important one wins (alarm beats chirps) */
    static const uint8_t prio[SND_COUNT] = {
        [SND_NONE] = 0, [SND_TICK] = 1, [SND_REMINDER] = 1, [SND_OK] = 2, [SND_ARMING] = 2, [SND_ARMED] = 2,
        [SND_CARE] = 3, [SND_ERROR] = 3, [SND_FAULT] = 4, [SND_ALERT] = 5, [SND_ALARM] = 6,
    };
    if (prio[s] >= prio[a->sound]) a->sound = (uint8_t)s;
}

static void set_mode(product_t *p, prod_mode_t m, uint32_t now, uint32_t duration_ms)
{
    p->mode = m;
    p->mode_since_ms = now;
    p->deadline_ms = now + duration_ms;
    p->code_step = CODE_IDLE;
    p->code_len = 0;
}

static bool expired(uint32_t now, uint32_t deadline)
{
    return (int32_t)(now - deadline) >= 0;
}

/* FNV-1a over salt and code. A 4-key code has only 256 values, so this only keeps
 * the code from sitting in plain text on the flash chip; it does not resist guessing. */
uint32_t product_code_hash(uint32_t salt, const uint8_t code[PROD_CODE_LEN])
{
    uint32_t h = 2166136261U;
    for (unsigned i = 0; i < 4; i++) h = (h ^ ((salt >> (8U * i)) & 0xFFU)) * 16777619U;
    for (unsigned i = 0; i < PROD_CODE_LEN; i++) h = (h ^ code[i]) * 16777619U;
    return h;
}

void product_init(product_t *p, const prod_config_t *cfg, uint32_t now)
{
    memset(p, 0, sizeof *p);
    p->cfg = *cfg;
    p->state = PS_STARTING;
    p->state_since_ms = now;
    set_mode(p, MODE_DISARMED, now, 0);
}

static bool armed_like(const product_t *p)
{
    return p->mode == MODE_ARMED || p->mode == MODE_GRACE || p->mode == MODE_ALARM;
}

void product_on_state(product_t *p, int8_t state, uint32_t now, prod_actions_t *a)
{
    if (state == PS_UNCERTAIN || state == p->state) return; /* UNCERTAIN keeps the previous state */
    const int8_t prev = p->state;
    p->state = state;
    p->state_since_ms = now;
    if (state == PS_FAULT) {
        emit(a, EV_FAULT, p->mode, 0);
        sound(a, SND_FAULT);
        p->unread++;
        return;
    }
    if (prev == PS_FAULT) emit(a, EV_FAULT_CLEAR, state, 0); /* valid windows again */
    if (state == PS_STARTING) return;                         /* the vote restarts */
    if ((prev == PS_FAULT || prev == PS_STARTING) && state == PS_IDLE) return; /* back to normal */
    if (p->mode == MODE_ARMED && p->alerting && state != PS_CARRIED) p->alerting = false;
    emit(a, EV_STATE, state, p->mode);
    if (state != PS_IDLE) p->unread++;

    switch (p->mode) {
    case MODE_DISARMED:
    case MODE_ARMING: /* exit delay: the owner may still be moving the box */
        if (state == PS_ROUGH) sound(a, SND_CARE);
        if (state == PS_OPENED && p->mode == MODE_DISARMED) a->show_summary = true;
        break;
    case MODE_ARMED:
        if (state == PS_OPENED) {
            set_mode(p, MODE_GRACE, now, PROD_GRACE_MS);
            p->cause = PS_OPENED;
            emit(a, EV_GRACE, PS_OPENED, PROD_GRACE_MS / 1000U);
            sound(a, SND_TICK);
        } else if (state == PS_CARRIED) {
            p->alerting = true;
            emit(a, EV_ALERT, PS_CARRIED, 0);
            sound(a, SND_ALERT);
        } else if (state == PS_ROUGH) {
            sound(a, SND_CARE);
        }
        break;
    case MODE_GRACE:
    case MODE_ALARM:
        if (state == PS_ROUGH) sound(a, SND_CARE);
        break;
    default:
        break;
    }
}

static void disarm(product_t *p, uint32_t now, prod_actions_t *a, prod_ev_t why)
{
    const prod_mode_t was = p->mode;
    set_mode(p, MODE_DISARMED, now, 0);
    p->alerting = false;
    p->wrong = 0;
    a->stop_sound = true;
    emit(a, why, was, 0);
    sound(a, SND_OK);
}

static void start_arming(product_t *p, uint32_t now, prod_actions_t *a)
{
    set_mode(p, MODE_ARMING, now, PROD_ARM_EXIT_MS);
    emit(a, EV_ARMING, PROD_ARM_EXIT_MS / 1000U, 0);
    sound(a, SND_ARMING);
}

static void code_digit(product_t *p, int key, uint32_t now, prod_actions_t *a)
{
    if (p->code_len < PROD_CODE_LEN) p->code[p->code_len++] = (uint8_t)key;
    p->code_last_ms = now;
    if (p->code_len < PROD_CODE_LEN) return;
    p->code_len = 0;

    if (p->code_step == CODE_NEW1) { /* first entry of a new code */
        memcpy(p->code_new, p->code, PROD_CODE_LEN);
        p->code_step = CODE_NEW2;
        sound(a, SND_TICK);
        return;
    }
    if (p->code_step == CODE_NEW2) { /* confirmation */
        if (memcmp(p->code_new, p->code, PROD_CODE_LEN) == 0) {
            p->cfg.code_salt = p->entropy ^ (p->cfg.code_salt * 1103515245U + 12345U) ^ now;
            p->cfg.code_hash = product_code_hash(p->cfg.code_salt, p->code);
            p->cfg.code_is_default = false;
            a->save_config = true;
            emit(a, EV_CODE_SET, 0, 0);
            sound(a, SND_OK);
        } else {
            emit(a, EV_CODE_FAIL, 0, 0);
            sound(a, SND_ERROR);
        }
        p->code_step = CODE_IDLE;
        memset(p->code_new, 0, sizeof p->code_new);
        memset(p->code, 0, sizeof p->code);
        return;
    }
    /* disarm attempt */
    const bool ok = product_code_hash(p->cfg.code_salt, p->code) == p->cfg.code_hash;
    memset(p->code, 0, sizeof p->code);
    if (ok) {
        disarm(p, now, a, EV_DISARMED);
        return;
    }
    p->wrong++;
    emit(a, EV_WRONG_CODE, p->mode, p->wrong);
    sound(a, SND_ERROR);
    p->unread++;
    if (p->wrong >= PROD_MAX_WRONG && (p->mode == MODE_ARMED || p->mode == MODE_GRACE)) {
        set_mode(p, MODE_ALARM, now, PROD_ALARM_SOUND_MS);
        p->cause = PROD_CAUSE_CODE;
        emit(a, EV_ALARM, PROD_CAUSE_CODE, p->wrong);
        sound(a, SND_ALARM);
    }
}

void product_on_key(product_t *p, int key, bool long_press, uint32_t now, prod_actions_t *a)
{
    /* Armed: every short press is a code digit; long presses do nothing, so a
     * stranger cannot reach the menus. Diagnostics stay on the serial console. */
    if (armed_like(p)) {
        if (!long_press) code_digit(p, key, now, a);
        return;
    }
    if (p->mode == MODE_ARMING) {
        if (!long_press && key == PK_UP) {
            set_mode(p, MODE_DISARMED, now, 0);
            emit(a, EV_ARM_CANCEL, 0, 0);
            sound(a, SND_OK);
        }
        return;
    }
    /* DISARMED */
    if (p->code_step == CODE_NEW1 || p->code_step == CODE_NEW2) {
        if (!long_press) code_digit(p, key, now, a);
        return;
    }
    if (long_press) {
        switch (key) {
        case PK_UP: start_arming(p, now, a); break;
        case PK_DOWN: a->diag = true; break;
        case PK_LEFT: a->calibrate = true; break; /* the UI checks the box is at rest, then logs */
        case PK_RIGHT:
            p->code_step = CODE_NEW1;
            p->code_len = 0;
            p->code_last_ms = now;
            sound(a, SND_TICK);
            break;
        default: break;
        }
        return;
    }
    switch (key) {
    case PK_UP: /* acknowledge / mute */
        a->stop_sound = true;
        if (p->unread || p->storage_warn) emit(a, EV_ACK, 0, p->unread);
        p->unread = 0;
        if (p->storage_warn) p->reminder_muted = true;
        break;
    case PK_LEFT: a->nav = -1; break;
    case PK_RIGHT: a->nav = +1; break;
    default: break;
    }
}

void product_on_env(product_t *p, bool valid, int32_t t_centi, int32_t rh_centi, uint32_t now, prod_actions_t *a)
{
    t_centi += p->cfg.t_offset_centi;
    if (valid && (t_centi < -4000 || t_centi > 8500 || rh_centi < 0 || rh_centi > 10000)) valid = false; /* range */
    if (!valid) {
        if (p->env_valid) emit(a, EV_ENV_FAULT, 0, 0);
        p->env_valid = false;
        return;
    }
    p->env_valid = true;
    p->env_ms = now;
    p->t_centi = t_centi;
    p->rh_centi = rh_centi;

    const bool rh_hi = rh_centi >= p->cfg.limit_rh_centi;
    const bool t_hi = t_centi >= p->cfg.limit_t_centi;
    const bool rh_ok = rh_centi < p->cfg.limit_rh_centi - PROD_RH_HYST_CENTI;
    const bool t_ok = t_centi < p->cfg.limit_t_centi - PROD_T_HYST_CENTI;
    if (rh_hi || t_hi) {
        if (!p->env_over) {
            p->env_over = true;
            p->env_over_since_ms = now;
        }
        p->storage_why = (uint8_t)((rh_hi ? 1U : 0U) | (t_hi ? 2U : 0U));
        if (!p->storage_warn && now - p->env_over_since_ms >= p->cfg.sustain_ms) {
            p->storage_warn = true;
            p->reminder_muted = false;
            p->last_reminder_ms = now;
            p->unread++;
            emit(a, EV_STORAGE_WARN, (int8_t)p->storage_why, (int16_t)(rh_hi ? rh_centi / 10 : t_centi / 10));
            if (p->mode == MODE_DISARMED) sound(a, SND_REMINDER); /* armed: log only, shown on the next open */
        }
    } else if (rh_ok && t_ok) {
        if (p->storage_warn) emit(a, EV_STORAGE_OK, 0, (int16_t)((now - p->env_over_since_ms) / 60000U));
        p->env_over = p->storage_warn = false;
        p->storage_why = 0;
    }
}

void product_tick(product_t *p, uint32_t now, prod_actions_t *a)
{
    if (p->code_len > 0 && now - p->code_last_ms >= PROD_CODE_TIMEOUT_MS) p->code_len = 0;
    if ((p->code_step == CODE_NEW1 || p->code_step == CODE_NEW2) && now - p->code_last_ms >= 2U * PROD_CODE_TIMEOUT_MS) {
        p->code_step = CODE_IDLE;
        p->code_len = 0;
        emit(a, EV_CODE_FAIL, 1, 0);
        sound(a, SND_ERROR);
    }
    if (p->env_valid && now - p->env_ms > PROD_ENV_STALE_MS) {
        p->env_valid = false;
        emit(a, EV_ENV_FAULT, 1, 0);
    }
    if (p->env_over && p->storage_warn) p->storage_over_s = (now - p->env_over_since_ms) / 1000U;

    switch (p->mode) {
    case MODE_ARMING:
        if (expired(now, p->deadline_ms)) {
            if (p->state == PS_OPENED || p->state == PS_FAULT) {
                set_mode(p, MODE_DISARMED, now, 0);
                emit(a, EV_ARM_FAIL, p->state, 0);
                sound(a, SND_ERROR);
            } else {
                set_mode(p, MODE_ARMED, now, 0);
                p->wrong = 0;
                emit(a, EV_ARMED, 0, 0);
                sound(a, SND_ARMED);
            }
        }
        break;
    case MODE_GRACE:
        if (expired(now, p->deadline_ms)) {
            set_mode(p, MODE_ALARM, now, PROD_ALARM_SOUND_MS);
            emit(a, EV_ALARM, p->cause, 0);
            sound(a, SND_ALARM);
        }
        break;
    case MODE_DISARMED:
        if (p->storage_warn && !p->reminder_muted && now - p->last_reminder_ms >= PROD_REMINDER_MS) {
            p->last_reminder_ms = now;
            sound(a, SND_REMINDER);
        }
        break;
    default:
        break;
    }
}

void product_service(product_t *p, bool arm, uint32_t now, prod_actions_t *a)
{
    if (arm) {
        if (p->mode == MODE_DISARMED) start_arming(p, now, a);
    } else if (p->mode != MODE_DISARMED) {
        emit(a, EV_SERVICE, p->mode, 0);
        disarm(p, now, a, EV_DISARMED);
    }
}

uint32_t product_seconds_left(const product_t *p, uint32_t now)
{
    if (p->mode != MODE_ARMING && p->mode != MODE_GRACE) return 0;
    if (expired(now, p->deadline_ms)) return 0;
    return (p->deadline_ms - now + 999U) / 1000U;
}

bool product_code_entry_active(const product_t *p)
{
    return p->code_len > 0 || p->code_step == CODE_NEW1 || p->code_step == CODE_NEW2;
}
