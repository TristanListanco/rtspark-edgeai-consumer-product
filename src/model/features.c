/* Feature extraction for one window. Spec: docs/03-feature-spec.md (version 1). */
#include "ks_features.h"

#define MAX_WINDOW KS_WINDOW /* scratch buffer m[] is sized for one window (400 bytes of stack) */

const char *const ks_feature_names[KS_N_FEATURES] = {
    "acc_mag_mean", "acc_mag_std", "acc_mag_min", "acc_mag_max", "acc_mag_p2p", "acc_mag_jerk", "acc_mag_cross",
    "acc_x_mean",   "acc_y_mean",  "acc_z_mean",  "acc_x_std",   "acc_y_std",   "acc_z_std",
    "gyr_mag_mean", "gyr_mag_std", "gyr_mag_max", "gyr_x_std",   "gyr_y_std",   "gyr_z_std",
    "als_mean",     "als_min",     "als_max",     "als_delta",   "ps_mean",     "ps_max",       "ir_mean",
};

static int16_t sat16(int64_t v)
{
    return v > 32767 ? 32767 : (v < -32768 ? -32768 : (int16_t)v);
}

/* floor(sqrt(x)), exact: bit-by-bit method */
static uint32_t isqrt_u64(uint64_t x)
{
    uint64_t r = 0, bit = (uint64_t)1 << 62;
    while (bit > x) bit >>= 2;
    while (bit != 0) {
        if (x >= r + bit) {
            x -= r + bit;
            r = (r >> 1) + bit;
        } else {
            r >>= 1;
        }
        bit >>= 2;
    }
    return (uint32_t)r;
}

/* Square-root estimate. On the Cortex-M4F this is one VSQRT instruction: with -Os and errno
 * semantics GCC calls newlib's sqrtf() instead, which made feature extraction take 930 us.
 * Precision does not matter: isqrt_u32() corrects the estimate to the exact value. */
#define FORCE_INLINE static inline __attribute__((always_inline))
#if defined(__arm__) && defined(__ARM_FP) && (__ARM_FP & 4) /* 32-bit Arm with a single-precision FPU */
FORCE_INLINE float sqrt_estimate(float x)
{
    float r;
    __asm__("vsqrt.f32 %0, %1" : "=t"(r) : "t"(x));
    return r;
}
#else
FORCE_INLINE float sqrt_estimate(float x)
{
    return __builtin_sqrtf(x);
}
#endif

/* floor(sqrt(x)) for the 200+200 magnitudes per window: hardware estimate, then made exact.
 * (float)x can be off by up to 128 near 2^32, so the estimate can be one too high or low. */
FORCE_INLINE uint32_t isqrt_u32(uint32_t x)
{
    uint32_t r = (uint32_t)sqrt_estimate((float)x);
    while (r > 0 && (uint64_t)r * r > x) r--;
    while ((uint64_t)(r + 1) * (r + 1) <= x) r++;
    return r;
}

typedef struct {
    int64_t sum, sumsq;
    int32_t min, max;
} acc_t;

static void acc_init(acc_t *a)
{
    a->sum = a->sumsq = 0;
    a->min = INT32_MAX;
    a->max = INT32_MIN;
}

FORCE_INLINE void acc_add(acc_t *a, int32_t v)
{
    a->sum += v;
    a->sumsq += (int64_t)v * v;
    if (v < a->min) a->min = v;
    if (v > a->max) a->max = v;
}

static int64_t acc_mean(const acc_t *a, unsigned n)
{
    return a->sum / (int64_t)n; /* C division truncates toward zero, as the spec says */
}

static int64_t acc_std(const acc_t *a, unsigned n)
{
    int64_t nn = (int64_t)n;
    int64_t num = nn * a->sumsq - a->sum * a->sum; /* >= 0 */
    return (int64_t)isqrt_u64((uint64_t)(num / (nn * nn)));
}

int ks_features(const ks_sample_t *w, unsigned n, int16_t out[KS_N_FEATURES])
{
    if (n < 2 || n > MAX_WINDOW) return -1;

    uint16_t m[MAX_WINDOW]; /* accel magnitude <= 56755 fits uint16; kept for the second pass */
    acc_t am, gm, ax[6], als, ps, ir;
    acc_init(&am);
    acc_init(&gm);
    acc_init(&als);
    acc_init(&ps);
    acc_init(&ir);
    for (int k = 0; k < 6; k++) acc_init(&ax[k]);
    int64_t jerk_sum = 0;

    for (unsigned i = 0; i < n; i++) {
        const ks_sample_t *s = &w[i];
        const int32_t v[6] = {s->ax, s->ay, s->az, s->gx, s->gy, s->gz};
        for (int k = 0; k < 6; k++) acc_add(&ax[k], v[k]);
        uint32_t a2 = (uint32_t)(v[0] * v[0]) + (uint32_t)(v[1] * v[1]) + (uint32_t)(v[2] * v[2]);
        uint32_t g2 = (uint32_t)(v[3] * v[3]) + (uint32_t)(v[4] * v[4]) + (uint32_t)(v[5] * v[5]);
        m[i] = (uint16_t)isqrt_u32(a2);
        acc_add(&am, m[i]);
        acc_add(&gm, (int32_t)isqrt_u32(g2));
        if (i > 0) jerk_sum += m[i] > m[i - 1] ? m[i] - m[i - 1] : m[i - 1] - m[i];
        acc_add(&als, s->als);
        acc_add(&ps, s->ps);
        acc_add(&ir, s->ir);
    }

    const int64_t m_mean = acc_mean(&am, n), m_std = acc_std(&am, n);
    const int64_t h = m_std / 2, hi = m_mean + h, lo = m_mean - h;
    int state = 0, cross = 0;
    for (unsigned i = 0; i < n; i++) {
        if (m[i] > hi) {
            if (state == -1) cross++;
            state = 1;
        } else if (m[i] < lo) {
            if (state == 1) cross++;
            state = -1;
        }
    }

    const int64_t f[KS_N_FEATURES] = {
        m_mean, m_std, am.min, am.max, (int64_t)am.max - am.min, jerk_sum / (int64_t)(n - 1), cross,
        acc_mean(&ax[0], n), acc_mean(&ax[1], n), acc_mean(&ax[2], n),
        acc_std(&ax[0], n), acc_std(&ax[1], n), acc_std(&ax[2], n),
        acc_mean(&gm, n), acc_std(&gm, n), gm.max,
        acc_std(&ax[3], n), acc_std(&ax[4], n), acc_std(&ax[5], n),
        acc_mean(&als, n), als.min, als.max, (int64_t)w[n - 1].als - w[0].als,
        acc_mean(&ps, n), ps.max, acc_mean(&ir, n),
    };
    for (int k = 0; k < KS_N_FEATURES; k++) out[k] = sat16(f[k]);
    return 0;
}
