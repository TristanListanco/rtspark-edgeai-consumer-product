/*
 * KeepSafe Box classifier (M5). The trained model comes from ml/train.py through
 * src/model/keepsafe_model.h (emlearn, int16 features); until the dataset is frozen
 * that file holds a PLACEHOLDER that always answers IDLE.
 */
#ifndef MODEL_H
#define MODEL_H

#include <stdbool.h>
#include <stdint.h>

#include "ks_features.h"

#define KS_N_CLASSES 4
typedef enum { KS_IDLE = 0, KS_CARRIED = 1, KS_OPENED = 2, KS_ROUGH = 3 } ks_class_t;
extern const char *const ks_class_names[KS_N_CLASSES];

typedef struct {
    bool placeholder;
    const char *description;
    unsigned feature_spec, trees, nodes, leaves, table_bytes;
    int16_t base_rough_acc_max, base_opened_als_max, base_carried_acc_std;
} ks_model_info_t;

void ks_model_info(ks_model_info_t *info);

/* Trained model. Returns the class (argmax of proba, first one on a tie, exactly as
 * emlearn's eml_trees_predict) or -1 on error; proba gets the averaged tree votes. */
int ks_classify(const int16_t f[KS_N_FEATURES], float proba[KS_N_CLASSES]);

/* Threshold baseline: ROUGH if acc_mag_max > G, else OPENED if als_max > L,
 * else CARRIED if acc_mag_std > S, else IDLE. Thresholds fitted by ml/train.py. */
int ks_baseline(const int16_t f[KS_N_FEATURES]);

/* One real 2 s window from the M4 bench capture (src/model/ref_window.c), for `model bench` */
extern const ks_sample_t ks_ref_window[KS_WINDOW];

#endif /* MODEL_H */
