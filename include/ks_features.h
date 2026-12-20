/*
 * KeepSafe Box classifier features, per docs/03-feature-spec.md.
 * Integer-only and bit-identical to ml/features.py (ml/test_features.py checks it).
 * No FreeRTOS or HAL dependency, so the host test compiles this file unchanged.
 */
#ifndef KS_FEATURES_H
#define KS_FEATURES_H

#include <stdint.h>

#define KS_FEATURE_SPEC_VERSION 1
#define KS_WINDOW 200
#define KS_N_FEATURES 26

/* Indices of the features the threshold baseline uses (docs/03-feature-spec.md section 3) */
enum { KS_F_ACC_MAG_STD = 1, KS_F_ACC_MAG_MAX = 3, KS_F_ALS_MAX = 21 };

typedef struct {
    int16_t ax, ay, az, gx, gy, gz; /* raw ICM-20608 */
    uint16_t als, ps, ir;           /* latest AP3216C reading before this IMU sample */
} ks_sample_t;

/* Computes the features of n consecutive samples (n >= 2; KS_WINDOW in the product).
 * Returns 0, or -1 if n is out of range. */
int ks_features(const ks_sample_t *w, unsigned n, int16_t out[KS_N_FEATURES]);

/* Feature names in output order, for logs. */
extern const char *const ks_feature_names[KS_N_FEATURES];

#endif /* KS_FEATURES_H */
