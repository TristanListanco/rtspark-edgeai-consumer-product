#include "replay.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "FreeRTOS.h"
#include "console.h"
#include "cycles.h"
#include "ks_features.h"
#include "model.h"
#include "task.h"

#define LINE_MAX     96
#define IDLE_TIMEOUT 10000U
#define ACK_EVERY    10U

static ks_sample_t win[KS_WINDOW];

static bool parse_sample(char *s, ks_sample_t *out)
{
    long v[9];
    char *p = s + 2; /* after "S," */
    for (unsigned i = 0; i < 9; i++) {
        char *end;
        v[i] = strtol(p, &end, 10);
        if (end == p) return false;
        if (i < 6 && (v[i] < INT16_MIN || v[i] > INT16_MAX)) return false;
        if (i >= 6 && (v[i] < 0 || v[i] > UINT16_MAX)) return false;
        p = end;
        if (i < 8) {
            if (*p != ',') return false;
            p++;
        }
    }
    *out = (ks_sample_t){(int16_t)v[0], (int16_t)v[1], (int16_t)v[2], (int16_t)v[3], (int16_t)v[4],
                         (int16_t)v[5], (uint16_t)v[6], (uint16_t)v[7], (uint16_t)v[8]};
    return true;
}

static void reply_window(unsigned n_win)
{
    int16_t f[KS_N_FEATURES];
    float p[KS_N_CLASSES] = {0};
    uint32_t c0 = cycles_now();
    ks_features(win, KS_WINDOW, f);
    int cls = ks_classify(f, p);
    uint32_t cyc = cycles_now() - c0;
    char buf[240];
    int len = snprintf(buf, sizeof buf, "R,%u,%d,%ld,%ld,%ld,%ld,%lu", n_win, cls, (long)(p[0] * 1e6f + 0.5f),
                       (long)(p[1] * 1e6f + 0.5f), (long)(p[2] * 1e6f + 0.5f), (long)(p[3] * 1e6f + 0.5f), cyc);
    for (unsigned i = 0; i < KS_N_FEATURES && len > 0 && (size_t)len < sizeof buf; i++)
        len += snprintf(buf + len, sizeof buf - (size_t)len, ",%d", f[i]);
    console_printf("%s", buf);
}

void replay_run(void)
{
    ks_model_info_t mi;
    ks_model_info(&mi);
    console_printf("replay: ready, window %u samples, %u features, model %s; send S lines, W, Q", KS_WINDOW,
                   KS_N_FEATURES, mi.placeholder ? "PLACEHOLDER" : "trained");
    char line[LINE_MAX + 1];
    unsigned len = 0, have = 0, n_win = 0, errors = 0;
    for (;;) {
        int c = console_getc(IDLE_TIMEOUT);
        if (c < 0) {
            console_printf("replay: timeout");
            break;
        }
        if (c != '\n' && c != '\r') {
            if (len < LINE_MAX) line[len++] = (char)c;
            continue;
        }
        if (len == 0) continue;
        line[len] = '\0';
        len = 0;
        if (line[0] == 'S' && line[1] == ',') {
            if (have >= KS_WINDOW || !parse_sample(line, &win[have])) {
                errors++;
                console_printf("replay: bad sample line %u", have);
                continue;
            }
            have++;
            if (have % ACK_EVERY == 0U) console_printf("replay: +%u", have);
        } else if (line[0] == 'W') {
            if (have != KS_WINDOW) {
                console_printf("replay: window has %u samples, need %u", have, KS_WINDOW);
                errors++;
            } else {
                reply_window(++n_win);
            }
            have = 0;
        } else if (line[0] == 'Q') {
            break;
        } else {
            console_printf("replay: unknown line '%.20s'", line);
            errors++;
        }
    }
    console_printf("replay: done, %u windows, %u errors", n_win, errors);
}
