/*
 * Host unit test of the decision logic (src/app/product.c), concept section 5.1/5.2.
 * Build and run: sh test/host/run.sh
 */
#include <stdio.h>
#include <string.h>

#include "product.h"

static int failures, checks;
#define CHECK(cond, ...)                                                                                     \
    do {                                                                                                    \
        checks++;                                                                                           \
        if (!(cond)) {                                                                                      \
            failures++;                                                                                     \
            printf("FAIL %s:%d: ", __FILE__, __LINE__);                                                     \
            printf(__VA_ARGS__);                                                                            \
            printf("\n");                                                                                   \
        }                                                                                                   \
    } while (0)

static product_t p;
static prod_actions_t a;
static uint32_t now;

static bool has_ev(prod_ev_t t)
{
    for (unsigned i = 0; i < a.n_ev; i++)
        if (a.ev[i].type == t) return true;
    return false;
}

static void reset(void)
{
    prod_config_t cfg = {.code_salt = 1234, .limit_rh_centi = 7000, .limit_t_centi = 3000, .sustain_ms = 600000U};
    cfg.code_hash = product_code_hash(cfg.code_salt, prod_default_code);
    cfg.code_is_default = true;
    now = 1000;
    product_init(&p, &cfg, now);
    memset(&a, 0, sizeof a);
    product_on_state(&p, PS_IDLE, now, &a);
}

static void step(uint32_t ms)
{
    memset(&a, 0, sizeof a);
    now += ms;
    product_tick(&p, now, &a);
}

static void state(int s)
{
    memset(&a, 0, sizeof a);
    product_on_state(&p, (int8_t)s, now, &a);
}

static void key(int k, bool long_press)
{
    memset(&a, 0, sizeof a);
    product_on_key(&p, k, long_press, now, &a);
}

static void code(const uint8_t c[4])
{
    for (unsigned i = 0; i < 4; i++) key(c[i], false);
}

static void arm(void)
{
    key(PK_UP, true);
    CHECK(p.mode == MODE_ARMING, "long UP arms with an exit delay");
    for (unsigned i = 0; i < 31; i++) step(1000);
    CHECK(p.mode == MODE_ARMED, "armed after 30 s with the lid closed (mode %s)", prod_mode_names[p.mode]);
}

int main(void)
{
    const uint8_t wrong[4] = {PK_LEFT, PK_LEFT, PK_LEFT, PK_LEFT};

    /* DISARMED: events are logged, ROUGH chirps, nothing alarms */
    reset();
    state(PS_CARRIED);
    CHECK(has_ev(EV_STATE) && a.sound == SND_NONE, "disarmed CARRIED: log only");
    state(PS_ROUGH);
    CHECK(a.sound == SND_CARE, "disarmed ROUGH: handle-with-care chirp");
    state(PS_OPENED);
    CHECK(a.show_summary && a.sound == SND_NONE, "disarmed OPENED: summary, no alarm");
    CHECK(p.unread == 3, "three unread events (%u)", p.unread);
    state(PS_UNCERTAIN);
    CHECK(p.state == PS_OPENED && a.n_ev == 0, "UNCERTAIN keeps the previous state, no event");
    key(PK_UP, false);
    CHECK(p.unread == 0 && has_ev(EV_ACK) && a.stop_sound, "UP short acknowledges and mutes");

    /* arming needs the lid closed at the end of the exit delay */
    reset();
    state(PS_OPENED);
    key(PK_UP, true);
    for (unsigned i = 0; i < 31; i++) step(1000);
    CHECK(p.mode == MODE_DISARMED, "lid still open after 30 s: not armed");
    reset();
    key(PK_UP, true);
    step(5000);
    key(PK_UP, false);
    CHECK(p.mode == MODE_DISARMED && p.unread == 0, "UP during the exit delay cancels arming");
    reset();
    key(PK_UP, true);
    state(PS_CARRIED); /* owner moves it to the shelf during the exit delay */
    CHECK(a.sound != SND_ALERT && p.mode == MODE_ARMING, "no alert during the exit delay");
    state(PS_IDLE);
    for (unsigned i = 0; i < 31; i++) step(1000);
    CHECK(p.mode == MODE_ARMED, "armed");

    /* ARMED + OPENED: 15 s grace, then alarm; the right code disarms */
    reset();
    arm();
    state(PS_OPENED);
    CHECK(p.mode == MODE_GRACE && has_ev(EV_GRACE), "armed OPENED starts the grace period");
    step(14000);
    CHECK(p.mode == MODE_GRACE, "still in grace after 14 s");
    step(1000);
    CHECK(p.mode == MODE_ALARM && has_ev(EV_ALARM) && a.sound == SND_ALARM, "alarm at 15 s");
    code(prod_default_code);
    CHECK(p.mode == MODE_DISARMED && has_ev(EV_DISARMED) && a.stop_sound, "the code stops the alarm");

    reset();
    arm();
    state(PS_OPENED);
    step(5000);
    code(prod_default_code);
    CHECK(p.mode == MODE_DISARMED, "code within the grace period: no alarm");

    /* wrong codes */
    reset();
    arm();
    code(wrong);
    CHECK(p.mode == MODE_ARMED && has_ev(EV_WRONG_CODE) && a.sound == SND_ERROR, "one wrong code: error beep");
    code(wrong);
    code(wrong);
    CHECK(p.mode == MODE_ALARM && has_ev(EV_ALARM), "three wrong codes: alarm");
    code(prod_default_code);
    CHECK(p.mode == MODE_DISARMED, "the right code still disarms");

    /* a slow digit is forgotten after 5 s */
    reset();
    arm();
    key(PK_UP, false);
    key(PK_UP, false);
    step(6000);
    key(PK_DOWN, false);
    key(PK_DOWN, false);
    CHECK(p.mode == MODE_ARMED && p.code_len == 2, "digits older than 5 s are dropped");

    /* armed: long presses and navigation do nothing */
    reset();
    arm();
    key(PK_DOWN, true);
    CHECK(!a.diag && p.mode == MODE_ARMED, "no diagnostics page from the keys while armed");

    /* ARMED + CARRIED: alert while it lasts; ROUGH: chirp */
    reset();
    arm();
    state(PS_CARRIED);
    CHECK(p.alerting && has_ev(EV_ALERT) && a.sound == SND_ALERT, "armed CARRIED: removal alert");
    state(PS_IDLE);
    CHECK(!p.alerting && p.mode == MODE_ARMED, "alert ends when it is put down; still armed");
    state(PS_ROUGH);
    CHECK(a.sound == SND_CARE && p.mode == MODE_ARMED, "armed ROUGH: chirp + log");

    /* SENSOR FAULT */
    reset();
    state(PS_FAULT);
    CHECK(has_ev(EV_FAULT) && a.sound == SND_FAULT, "fault: logged with a chirp");
    state(PS_STARTING);
    CHECK(has_ev(EV_FAULT_CLEAR) && p.state == PS_STARTING, "valid windows again: fault cleared, vote restarts");
    state(PS_IDLE);
    CHECK(p.state == PS_IDLE && a.n_ev == 0, "back to IDLE without another event");
    reset();
    state(PS_FAULT);
    state(PS_CARRIED);
    CHECK(has_ev(EV_FAULT_CLEAR) && has_ev(EV_STATE), "fault straight to CARRIED: cleared + state logged");
    reset();
    key(PK_UP, true);
    state(PS_FAULT);
    for (unsigned i = 0; i < 31; i++) step(1000);
    CHECK(p.mode == MODE_DISARMED, "does not arm with a sensor fault");

    /* new code: enter twice */
    reset();
    const uint8_t mine[4] = {PK_RIGHT, PK_LEFT, PK_DOWN, PK_UP};
    key(PK_RIGHT, true);
    code(mine);
    code(mine);
    CHECK(a.save_config && has_ev(EV_CODE_SET) && !p.cfg.code_is_default, "new code saved");
    arm();
    code(prod_default_code);
    CHECK(p.mode == MODE_ARMED, "the old code no longer works");
    code(mine);
    CHECK(p.mode == MODE_DISARMED, "the new code works");
    reset();
    key(PK_RIGHT, true);
    code(mine);
    code(wrong);
    CHECK(has_ev(EV_CODE_FAIL) && p.cfg.code_is_default, "mismatched repeat: code unchanged");

    /* storage rule: RH >= 70 % sustained 10 min */
    reset();
    memset(&a, 0, sizeof a);
    product_on_env(&p, true, 2500, 7100, now, &a);
    CHECK(!p.storage_warn && p.env_over, "over the limit: timing starts");
    for (unsigned i = 0; i < 9 * 12; i++) { /* 9 min of 5 s readings */
        now += 5000;
        memset(&a, 0, sizeof a);
        product_on_env(&p, true, 2500, 7100, now, &a);
    }
    CHECK(!p.storage_warn, "no warning before 10 min");
    for (unsigned i = 0; i < 13; i++) {
        now += 5000;
        memset(&a, 0, sizeof a);
        product_on_env(&p, true, 2500, 7100, now, &a);
        if (p.storage_warn) break;
    }
    CHECK(p.storage_warn && has_ev(EV_STORAGE_WARN) && a.sound == SND_REMINDER, "warning after 10 min, with a chirp");
    memset(&a, 0, sizeof a);
    product_on_env(&p, true, 2500, 6900, now + 5000, &a);
    CHECK(p.storage_warn, "69 %%: inside the 2 %% hysteresis, still warning");
    memset(&a, 0, sizeof a);
    product_on_env(&p, true, 2500, 6700, now + 10000, &a);
    CHECK(!p.storage_warn && has_ev(EV_STORAGE_OK), "67 %%: cleared");
    memset(&a, 0, sizeof a);
    product_on_env(&p, true, 2500, 7100, now + 15000, &a);
    memset(&a, 0, sizeof a);
    product_on_env(&p, true, 2500, 6500, now + 20000, &a);
    CHECK(!p.storage_warn && !p.env_over && a.n_ev == 0, "a short spike never warns");
    memset(&a, 0, sizeof a);
    product_on_env(&p, true, 9900, 5000, now + 25000, &a); /* 99 C: out of range */
    CHECK(!p.env_valid && has_ev(EV_ENV_FAULT), "implausible reading: env fault");

    /* armed: storage warning is logged only */
    reset();
    p.cfg.sustain_ms = 10000;
    arm();
    for (unsigned i = 0; i < 4; i++) {
        now += 5000;
        memset(&a, 0, sizeof a);
        product_on_env(&p, true, 3100, 5000, now, &a);
    }
    CHECK(p.storage_warn && a.sound == SND_NONE, "armed: storage warning without sound");

    printf("%s: %d checks, %d failed\n", failures ? "FAIL" : "PASS", checks, failures);
    return failures != 0;
}
