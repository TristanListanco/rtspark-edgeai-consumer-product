#!/usr/bin/env python3
"""M5: reproducible check of the emlearn threshold fix in ml/model_export.py.

scikit-learn sends a sample left when x <= t, with t a midpoint such as 123.5. emlearn's
int16 export writes int(t) and the C code goes left when x < int(t), so a sample with
x == floor(t) takes the other branch. model_export.to_emlearn writes floor(t) + 1 instead.

This fits a decision tree and a random forest (the two model kinds ml/train.py can select)
on seeded integer data, 26 int16 features as in the product, with values from a narrow range
so that many samples lie exactly on a threshold. It then compares scikit-learn's predictions
with the host-compiled C model, exported (a) by emlearn as is and (b) with the fix.

Usage: .venv/bin/python ml/check_export.py      (exit 1 if the fixed export ever disagrees)
"""
import os
import sys

import emlearn
import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.tree import DecisionTreeClassifier

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import model_export as mx  # noqa: E402

SEED = 20261220
N_TRAIN, N_TEST, N_FEAT = 3000, 3000, 26


def data(rng, n):
    X = rng.integers(-40, 40, size=(n, N_FEAT)).astype(np.int16)
    y = (X[:, 0] > 2).astype(int) + 2 * (X[:, 7] > -5).astype(int)  # 4 classes on integer cut points
    flip = rng.random(n) < 0.1
    y[flip] = rng.integers(0, 4, size=int(flip.sum()))
    return X, y


def agreement(w, clf, X):
    return float(np.mean(np.asarray(w.predict(X)) == clf.predict(X)))


def main() -> int:
    rng = np.random.default_rng(SEED)
    Xtr, ytr = data(rng, N_TRAIN)
    Xte, yte = data(rng, N_TEST)
    models = {
        "tree depth 8": DecisionTreeClassifier(max_depth=8, min_samples_leaf=2, random_state=SEED),
        "forest 20 x depth 8": RandomForestClassifier(n_estimators=20, max_depth=8, min_samples_leaf=2,
                                                      random_state=SEED, n_jobs=1),
    }
    print(f"seed {SEED}; {N_TRAIN} training and {N_TEST} new samples; {N_FEAT} int16 features in -40..39")
    print(f"{'model':<22}{'samples':<10}{'emlearn as is':>16}{'fixed export':>15}")
    worst_fixed = 1.0
    for name, clf in models.items():
        clf.fit(Xtr, ytr)
        raw = emlearn.convert(clf, method="loadable", dtype="int16_t", leaf_bits=8)
        fixed = mx.to_emlearn(clf)
        for part, X in (("training", Xtr), ("new", Xte)):
            a_raw, a_fix = agreement(raw, clf, X), agreement(fixed, clf, X)
            worst_fixed = min(worst_fixed, a_fix)
            print(f"{name:<22}{part:<10}{100 * (1 - a_raw):>12.1f} % ≠{100 * (1 - a_fix):>11.1f} % ≠")
    print("(≠ = share of samples where the C model's class differs from scikit-learn's)")
    ok = worst_fixed == 1.0
    print("PASS: the fixed export agrees with scikit-learn on every sample" if ok else
          "FAIL: the fixed export disagrees with scikit-learn")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
