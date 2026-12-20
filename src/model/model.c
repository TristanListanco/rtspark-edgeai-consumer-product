/* Wraps the generated emlearn model. The only file that includes keepsafe_model.h:
 * the emlearn runtime defines non-static functions in its header. */
#include "model.h"

/* emlearn's headers are vendored unmodified; silence their two harmless warnings here only */
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wtype-limits"
#pragma GCC diagnostic ignored "-Wunused-function"
#include "keepsafe_model.h"
#pragma GCC diagnostic pop

_Static_assert(KS_MODEL_N_FEATURES == KS_N_FEATURES, "model and feature spec disagree on the feature count");
_Static_assert(KS_MODEL_FEATURE_SPEC == KS_FEATURE_SPEC_VERSION, "model was trained on another feature spec");
_Static_assert(KS_MODEL_N_CLASSES == KS_N_CLASSES, "model and firmware disagree on the classes");

const char *const ks_class_names[KS_N_CLASSES] = {"IDLE", "CARRIED", "OPENED", "ROUGH"};

void ks_model_info(ks_model_info_t *info)
{
    info->placeholder = KS_MODEL_PLACEHOLDER != 0;
    info->description = KS_MODEL_DESCRIPTION;
    info->feature_spec = KS_MODEL_FEATURE_SPEC;
    info->trees = KS_MODEL_TREES;
    info->nodes = KS_MODEL_NODES;
    info->leaves = KS_MODEL_LEAVES;
    info->table_bytes = KS_MODEL_TABLE_BYTES;
    info->base_rough_acc_max = KS_BASELINE_ROUGH_ACC_MAG_MAX;
    info->base_opened_als_max = KS_BASELINE_OPENED_ALS_MAX;
    info->base_carried_acc_std = KS_BASELINE_CARRIED_ACC_MAG_STD;
}

int ks_classify(const int16_t f[KS_N_FEATURES], float proba[KS_N_CLASSES])
{
    if (ks_forest_predict_proba(f, KS_N_FEATURES, proba, KS_N_CLASSES) != 0) return -1;
    int best = -1;
    float best_p = 0.0f;
    for (int i = 0; i < KS_N_CLASSES; i++) {
        if (proba[i] > best_p) {
            best = i;
            best_p = proba[i];
        }
    }
    return best;
}

/* int16 constants: a threshold of 32767 (rule disabled, as in the placeholder) is then a
 * plain comparison instead of a "comparison is always false" warning */
static const int16_t base_rough = KS_BASELINE_ROUGH_ACC_MAG_MAX;
static const int16_t base_opened = KS_BASELINE_OPENED_ALS_MAX;
static const int16_t base_carried = KS_BASELINE_CARRIED_ACC_MAG_STD;

int ks_baseline(const int16_t f[KS_N_FEATURES])
{
    if (f[KS_F_ACC_MAG_MAX] > base_rough) return KS_ROUGH;
    if (f[KS_F_ALS_MAX] > base_opened) return KS_OPENED;
    if (f[KS_F_ACC_MAG_STD] > base_carried) return KS_CARRIED;
    return KS_IDLE;
}
