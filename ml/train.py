#!/usr/bin/env python3
"""M5: threshold baseline, model selection, final model, held-out evaluation and C export.

Procedure (fixed before any data was recorded):
  1. Verify the dataset against data/FREEZE.json; stop if anything changed.
  2. Windows: data/PROTOCOL.md section 1 via ml/dataset.py, minus data/exclusions.csv.
     Features: docs/03-feature-spec.md via ml/features.py.
  3. Baseline: ROUGH if acc_mag_max > G, else OPENED if als_max > L, else CARRIED if
     acc_mag_std > S, else IDLE. G, L and S are picked on the training sessions by grid
     search over each feature's 0..100th percentiles (step 5), maximising macro-F1.
  4. Model: every candidate in CANDIDATES is scored by leave-one-plan-session-out
     cross-validation on the TRAINING sessions only (pooled out-of-fold macro-F1). The
     best one wins, and among those within SELECT_TOL of it the smallest (fewest nodes).
  5. Fit the winner on all training windows, export it to C (src/model/keepsafe_model.h),
     and check that the host-compiled C model gives the same answers as scikit-learn.
  6. Evaluate baseline and model ONCE on the held-out test sessions, using the C model's
     own predictions, i.e. what the MCU computes. Each run is appended to
     docs/evidence/m5/test-evaluations.log, so every look at the test set is on record.

Outputs in docs/evidence/m5/: report.md, report.json, cv_results.csv,
misclassified_test.csv, confusion_*.png, test-evaluations.log, and golden.csv
(scikit-learn's prediction for every window, for the M6 on-board replay).

Usage: .venv/bin/python ml/train.py            (after ml/freeze_dataset.py)
"""
import argparse
import csv
import datetime as dt
import json
import os
import platform
import subprocess
import sys
import warnings

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import check_dataset as chk  # noqa: E402
import dataset as ds  # noqa: E402
import features as F  # noqa: E402
import model_export as mx  # noqa: E402

SEED = 20261220
SELECT_TOL = 0.005
IDLE, CARRIED, OPENED, ROUGH = range(4)
BASELINE_RULES = (  # (threshold name, feature, class), in priority order
    ("rough_acc_mag_max", "acc_mag_max", ROUGH),
    ("opened_als_max", "als_max", OPENED),
    ("carried_acc_mag_std", "acc_mag_std", CARRIED),
)


def candidates():
    """The whole search space, fixed in advance. Every option fits easily (ml/footprint.py --worst-case)."""
    for depth in (4, 6, 8):
        for leaf in (2, 5):
            for cw in (None, "balanced"):
                yield "tree", {"max_depth": depth, "min_samples_leaf": leaf, "class_weight": cw}
    for trees in (10, 20):
        for depth in (6, 8):
            for leaf in (2, 5):
                for cw in (None, "balanced"):
                    yield "forest", {"n_estimators": trees, "max_depth": depth, "min_samples_leaf": leaf,
                                     "class_weight": cw}


def largest_candidate() -> tuple[int, int]:
    trees = max(p.get("n_estimators", 1) for _, p in candidates())
    depth = max(p["max_depth"] for _, p in candidates())
    return trees, depth


def make(kind: str, params: dict):
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.tree import DecisionTreeClassifier
    if kind == "tree":
        return DecisionTreeClassifier(random_state=SEED, **params)
    return RandomForestClassifier(random_state=SEED, n_jobs=1, **params)


def n_nodes(clf) -> int:
    ests = getattr(clf, "estimators_", [clf])
    return int(sum(e.tree_.node_count for e in ests))


# ---- data ------------------------------------------------------------------------

def load_windows() -> dict:
    frozen = ds.verify_freeze()
    excluded = {(r["session"], int(r["trial"]), int(r["window"])) for r in csv.DictReader(open(chk.EXCL_CSV))}
    X, y, group, split, ref, start = [], [], [], [], [], []
    for r in ds.read_manifest():
        trials = ds.read_session_csv(f"data/sessions/{r['session']}.csv")
        for t, tr in sorted(trials.items()):
            for w, s in enumerate(ds.window_starts(len(tr["seq"]))):
                if (r["session"], t, w) in excluded:
                    continue
                imu = tr["imu"][s:s + ds.WIN]
                light = tr["light"][s:s + ds.WIN, :3].astype(np.int64)
                X.append(F.window_features(imu, light))
                y.append(ds.LABELS.index(r["label"]))
                group.append(r["plan_session"])
                split.append(r["split"])
                ref.append((r["session"], t, w))
                start.append(int(s))
    return {"X": np.array(X, dtype=np.int16).reshape(-1, F.N_FEATURES), "y": np.array(y), "group": np.array(group),
            "split": np.array(split), "ref": ref, "start": start, "freeze": frozen}


# ---- metrics ---------------------------------------------------------------------

def metrics(y_true, y_pred) -> dict:
    from sklearn.metrics import confusion_matrix, f1_score, precision_recall_fscore_support
    labels = list(range(len(ds.LABELS)))
    p, r, f, s = precision_recall_fscore_support(y_true, y_pred, labels=labels, zero_division=0)
    return {
        "macro_f1": float(f1_score(y_true, y_pred, labels=labels, average="macro", zero_division=0)),
        "accuracy": float(np.mean(np.asarray(y_true) == np.asarray(y_pred))) if len(y_true) else 0.0,
        "per_class": {ds.LABELS[i]: {"precision": float(p[i]), "recall": float(r[i]), "f1": float(f[i]),
                                      "support": int(s[i])} for i in labels},
        "confusion": confusion_matrix(y_true, y_pred, labels=labels).tolist(),
    }


def macro_f1(y_true, y_pred) -> float:
    """Macro-F1 over the four classes, F1 = 2TP / (2TP + FP + FN), 0 when undefined. Same value as
    sklearn's f1_score(labels=0..3, average="macro", zero_division=0), but fast enough for the
    baseline grid search."""
    k = len(ds.LABELS)
    cm = np.bincount(np.asarray(y_true) * k + np.asarray(y_pred), minlength=k * k).reshape(k, k)
    tp = np.diag(cm)
    denom = 2 * tp + (cm.sum(axis=0) - tp) + (cm.sum(axis=1) - tp)
    return float(np.mean(np.where(denom > 0, 2 * tp / np.maximum(denom, 1), 0.0)))


# ---- baseline --------------------------------------------------------------------

def baseline_predict(X: np.ndarray, th: dict) -> np.ndarray:
    """Same rule, same integer comparisons, as ks_baseline() in src/model/model.c."""
    pred = np.full(len(X), IDLE)
    for name, feat, cls in reversed(BASELINE_RULES):  # lowest priority first, so higher ones overwrite
        pred[X[:, F.FEATURES.index(feat)] > th[name]] = cls
    return pred


def fit_baseline(X: np.ndarray, y: np.ndarray) -> dict:
    grids = []
    for name, feat, _ in BASELINE_RULES:
        col = X[:, F.FEATURES.index(feat)].astype(np.int64)
        grids.append(np.unique(np.floor(np.percentile(col, np.arange(0, 101, 5))).astype(np.int64)))
    best, best_f1 = None, -1.0
    for g in grids[0]:
        for l_ in grids[1]:
            for s in grids[2]:
                th = dict(zip([r[0] for r in BASELINE_RULES], (int(g), int(l_), int(s))))
                f1 = macro_f1(y, baseline_predict(X, th))
                if f1 > best_f1:
                    best, best_f1 = th, f1
    return best


# ---- cross-validation ------------------------------------------------------------

def cv_predict(fit_predict, X, y, groups) -> np.ndarray:
    """Pooled out-of-fold predictions, leaving out one plan session at a time."""
    oof = np.full(len(y), -1)
    for g in np.unique(groups):
        test = groups == g
        oof[test] = fit_predict(X[~test], y[~test], X[test])
    return oof


def tool_versions() -> dict:
    import emlearn
    import sklearn
    v = {"python": platform.python_version(), "numpy": np.__version__, "scikit-learn": sklearn.__version__,
         "emlearn": getattr(emlearn, "__version__", "0.23.2")}
    gcc = os.path.expanduser("~/.platformio/packages/toolchain-gccarmnoneeabi/bin/arm-none-eabi-gcc")
    try:
        v["arm-none-eabi-gcc"] = subprocess.run([gcc, "-dumpversion"], capture_output=True, text=True).stdout.strip()
    except OSError:
        v["arm-none-eabi-gcc"] = "unknown"
    for key, path in (("FreeRTOS-Kernel", "lib/FreeRTOS/library.json"),
                      ("STM32CubeF4", os.path.expanduser("~/.platformio/packages/framework-stm32cubef4/package.json"))):
        try:
            v[key] = json.load(open(path))["version"]
        except (OSError, KeyError, ValueError):
            v[key] = "unknown"
    v["feature_spec"] = F.SPEC_VERSION
    return v


def git_describe() -> str:
    try:
        return subprocess.run(["git", "describe", "--tags", "--always", "--dirty"], capture_output=True,
                              text=True).stdout.strip() or "unknown"
    except OSError:
        return "unknown"


def plot_confusion(cm, title, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    cm = np.asarray(cm)
    fig, ax = plt.subplots(figsize=(4.6, 4.0), dpi=150)
    ax.imshow(cm, cmap="Blues")
    for i in range(cm.shape[0]):
        for j in range(cm.shape[1]):
            ax.text(j, i, str(cm[i, j]), ha="center", va="center",
                    color="white" if cm[i, j] > cm.max() / 2 else "black", fontsize=10)
    ax.set_xticks(range(len(ds.LABELS)), ds.LABELS, fontsize=8)
    ax.set_yticks(range(len(ds.LABELS)), ds.LABELS, fontsize=8)
    ax.set_xlabel("predicted")
    ax.set_ylabel("true")
    ax.set_title(title, fontsize=9)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default="docs/evidence/m5")
    ap.add_argument("--header", default=mx.HEADER)
    ap.add_argument("--reason", default="", help="why the test set is evaluated again (logged)")
    args = ap.parse_args()
    warnings.filterwarnings("ignore", category=UserWarning)
    os.makedirs(args.out, exist_ok=True)

    d = load_windows()
    X, y, groups = d["X"], d["y"], d["group"]
    tr, te = d["split"] == "train", d["split"] == "test"
    Xtr, ytr, gtr, Xte, yte = X[tr], y[tr], groups[tr].astype(str), X[te], y[te]
    if len(np.unique(gtr)) < 2:
        raise SystemExit("need at least two training plan sessions for cross-validation")
    print(f"windows: {tr.sum()} train ({', '.join(f'{ds.LABELS[c]} {np.sum(ytr == c)}' for c in range(4))}), "
          f"{te.sum()} test; training plan sessions {sorted(set(gtr.tolist()))}")

    # baseline: CV score for comparison, then fitted on all training windows
    base_oof = cv_predict(lambda a, b, c: baseline_predict(c, fit_baseline(a, b)), Xtr, ytr, gtr)
    base_th = fit_baseline(Xtr, ytr)
    print(f"baseline: CV macro-F1 {macro_f1(ytr, base_oof):.3f}, thresholds {base_th}")

    # model selection
    rows = []
    for kind, params in candidates():
        oof = cv_predict(lambda a, b, c: make(kind, params).fit(a, b).predict(c), Xtr, ytr, gtr)
        fold_f1 = {g: macro_f1(ytr[gtr == g], oof[gtr == g]) for g in np.unique(gtr)}
        nodes = n_nodes(make(kind, params).fit(Xtr, ytr))
        rows.append({"kind": kind, "params": params, "cv_macro_f1": macro_f1(ytr, oof),
                     "fold_macro_f1": fold_f1, "nodes_full_fit": nodes})
    best = max(r["cv_macro_f1"] for r in rows)
    chosen = min((r for r in rows if r["cv_macro_f1"] >= best - SELECT_TOL), key=lambda r: r["nodes_full_fit"])
    print(f"selected {chosen['kind']} {chosen['params']}: CV macro-F1 {chosen['cv_macro_f1']:.3f} "
          f"(best {best:.3f}), {chosen['nodes_full_fit']} nodes")
    with open(os.path.join(args.out, "cv_results.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["kind", "params", "cv_macro_f1", "nodes_full_fit"] + [f"fold_{g}" for g in sorted(set(gtr))])
        for r in sorted(rows, key=lambda r: -r["cv_macro_f1"]):
            w.writerow([r["kind"], json.dumps(r["params"]), f"{r['cv_macro_f1']:.4f}", r["nodes_full_fit"]] +
                       [f"{r['fold_macro_f1'][g]:.4f}" for g in sorted(set(gtr))])

    # final model, export, C check
    clf = make(chosen["kind"], chosen["params"]).fit(Xtr, ytr)
    version = git_describe()
    desc = f"{chosen['kind']} {json.dumps(chosen['params'])} trained {dt.date.today()} at {version}"
    wrapper, size = mx.write_header(clf, args.header, placeholder=False, description=desc.replace('"', "'"),
                                    baseline=base_th)
    agree_tr = mx.c_agreement(wrapper, clf, Xtr)

    # held-out test: once, logged
    log_path = os.path.join(args.out, "test-evaluations.log")
    previous = sum(1 for _ in open(log_path)) if os.path.exists(log_path) else 0
    if previous and not args.reason:
        raise SystemExit(f"the test set was already evaluated {previous} time(s) ({log_path}). Re-running "
                         "needs --reason, and the run is logged: tuning on test results is leakage.")
    c_pred = np.asarray(wrapper.predict(Xte), dtype=int)
    agree_te = mx.c_agreement(wrapper, clf, Xte)
    base_pred = baseline_predict(Xte, base_th)
    m_model, m_base = metrics(yte, c_pred), metrics(yte, base_pred)
    with open(log_path, "a") as f:
        f.write(f"{dt.datetime.now().isoformat(timespec='seconds')} git={version} freeze={d['freeze']['frozen_at']} "
                f"model={chosen['kind']} {json.dumps(chosen['params'])} test_windows={len(yte)} "
                f"model_macro_f1={m_model['macro_f1']:.4f} baseline_macro_f1={m_base['macro_f1']:.4f}"
                f"{' reason=' + json.dumps(args.reason) if args.reason else ''}\n")

    plot_confusion(m_model["confusion"], f"Model, held-out test (macro-F1 {m_model['macro_f1']:.3f})",
                   os.path.join(args.out, "confusion_test_model.png"))
    plot_confusion(m_base["confusion"], f"Baseline, held-out test (macro-F1 {m_base['macro_f1']:.3f})",
                   os.path.join(args.out, "confusion_test_baseline.png"))
    refs_te = [r for r, t in zip(d["ref"], te) if t]
    proba = np.asarray(wrapper.predict_proba(Xte)) if len(Xte) else np.zeros((0, 4))
    with open(os.path.join(args.out, "misclassified_test.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["session", "trial", "window", "true", "model", "baseline"] + [f"p_{l}" for l in ds.LABELS])
        for i in np.nonzero(c_pred != yte)[0]:
            w.writerow(list(refs_te[i]) + [ds.LABELS[yte[i]], ds.LABELS[c_pred[i]], ds.LABELS[base_pred[i]]] +
                       [f"{p:.3f}" for p in proba[i]])

    write_golden(d, clf, wrapper, os.path.join(args.out, "golden.csv"))

    importances = sorted(zip(F.FEATURES, clf.feature_importances_), key=lambda t: -t[1])
    report = {
        "generated": dt.datetime.now().isoformat(timespec="seconds"), "git": version, "seed": SEED,
        "freeze": {"frozen_at": d["freeze"]["frozen_at"], "git": d["freeze"]["git"]},
        "windows": {"train": {ds.LABELS[c]: int(np.sum(ytr == c)) for c in range(4)},
                    "test": {ds.LABELS[c]: int(np.sum(yte == c)) for c in range(4)},
                    "train_plan_sessions": sorted(set(gtr.tolist()))},
        "baseline": {"thresholds": base_th, "cv_macro_f1": macro_f1(ytr, base_oof), "test": m_base},
        "selection": {"rule": f"max pooled leave-one-plan-session-out macro-F1; within {SELECT_TOL} pick fewest nodes",
                      "candidates": len(rows), "chosen": chosen},
        "model": {"kind": chosen["kind"], "params": chosen["params"], "export": size,
                  "c_agreement_train": agree_tr, "c_agreement_test": agree_te, "test": m_model,
                  "top_features": [(n, round(float(v), 4)) for n, v in importances[:10]]},
        "test_evaluation_number": previous + 1, "versions": tool_versions(),
    }
    with open(os.path.join(args.out, "report.json"), "w") as f:
        json.dump(report, f, indent=2, default=lambda o: o.item() if hasattr(o, "item") else str(o))
    write_markdown(report, os.path.join(args.out, "report.md"))
    print(f"test (held-out, C model): macro-F1 {m_model['macro_f1']:.3f} vs baseline {m_base['macro_f1']:.3f}; "
          f"C = scikit-learn on {agree_tr:.2%} train / {agree_te:.2%} test windows")
    print(f"wrote {args.header} and {args.out}/report.md. Next: ml/footprint.py --port <port> for the MCU numbers.")
    return 0


def write_golden(d: dict, clf, wrapper, path: str) -> None:
    """Golden vectors for the M6 on-board replay (ml/replay.py): every window's
    reference and scikit-learn's class and probabilities. Raw samples stay in data/."""
    X = d["X"]
    sk_pred = clf.predict(X)
    sk_proba = clf.predict_proba(X)
    c_pred = np.asarray(wrapper.predict(X), dtype=int)
    order = [list(clf.classes_).index(c) if c in clf.classes_ else None for c in range(4)]
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["split", "session", "trial", "window", "start", "label", "sklearn_pred", "c_pred"] +
                    [f"p_{l}" for l in ds.LABELS])
        for i, (sid, t, win) in enumerate(d["ref"]):
            probs = [sk_proba[i][k] if k is not None else 0.0 for k in order]
            w.writerow([d["split"][i], sid, t, win, d["start"][i], ds.LABELS[d["y"][i]], int(sk_pred[i]),
                        int(c_pred[i])] + [repr(float(p)) for p in probs])


def write_markdown(r: dict, path: str) -> None:
    L = ds.LABELS

    def cls_table(m):
        out = ["| Class | Precision | Recall | F1 | Support |", "|---|---|---|---|---|"]
        out += [f"| {c} | {m['per_class'][c]['precision']:.3f} | {m['per_class'][c]['recall']:.3f} | "
                f"{m['per_class'][c]['f1']:.3f} | {m['per_class'][c]['support']} |" for c in L]
        return out

    def cm_table(cm):
        out = ["| true \\ predicted | " + " | ".join(L) + " |", "|---" * (len(L) + 1) + "|"]
        out += [f"| **{L[i]}** | " + " | ".join(str(v) for v in row) + " |" for i, row in enumerate(cm)]
        return out

    m, b = r["model"], r["baseline"]
    lines = [
        "# M5 model report (generated by `ml/train.py`)", "",
        f"Generated {r['generated']} at `{r['git']}`, dataset frozen {r['freeze']['frozen_at']}. "
        f"Test-set evaluation number **{r['test_evaluation_number']}** (see `test-evaluations.log`). "
        f"Seed {r['seed']}.", "",
        "## Data", "",
        "| Split | " + " | ".join(L) + " |", "|---" * (len(L) + 1) + "|",
        "| train | " + " | ".join(str(r["windows"]["train"][c]) for c in L) + " |",
        "| test | " + " | ".join(str(r["windows"]["test"][c]) for c in L) + " |", "",
        f"Windows are 2 s with a 1 s hop (overlapping). Training plan sessions: "
        f"{', '.join(r['windows']['train_plan_sessions'])}; the test split is plan session D.", "",
        "## Baseline vs. model on the held-out test sessions", "",
        "| | Macro-F1 | Accuracy | Leave-one-session-out CV macro-F1 (train) |", "|---|---|---|---|",
        f"| Threshold baseline | {b['test']['macro_f1']:.3f} | {b['test']['accuracy']:.3f} | {b['cv_macro_f1']:.3f} |",
        f"| {m['kind']} model (C, as on the MCU) | {m['test']['macro_f1']:.3f} | {m['test']['accuracy']:.3f} | "
        f"{r['selection']['chosen']['cv_macro_f1']:.3f} |", "",
        f"Baseline thresholds (integer features): ROUGH if `acc_mag_max > {b['thresholds']['rough_acc_mag_max']}`, "
        f"OPENED if `als_max > {b['thresholds']['opened_als_max']}`, CARRIED if "
        f"`acc_mag_std > {b['thresholds']['carried_acc_mag_std']}`, else IDLE.", "",
        "### Model, per class", ""] + cls_table(m["test"]) + ["", "### Model, confusion matrix", ""] + \
        cm_table(m["test"]["confusion"]) + ["", "### Baseline, per class", ""] + cls_table(b["test"]) + \
        ["", "### Baseline, confusion matrix", ""] + cm_table(b["test"]["confusion"]) + [
        "", "Plots: `confusion_test_model.png`, `confusion_test_baseline.png`. Every misclassified test window "
        "is listed in `misclassified_test.csv`, so each error can be explained.", "",
        "## Model selection", "",
        f"{r['selection']['candidates']} candidates (`cv_results.csv`). Rule: {r['selection']['rule']}. "
        f"Chosen: **{m['kind']}** `{json.dumps(m['params'])}`.", "",
        "## Export", "",
        f"{m['export']['trees']} trees, {m['export']['decision_nodes']} decision nodes, {m['export']['leaves']} "
        f"leaves, {m['export']['table_bytes']} bytes of tables in `src/model/keepsafe_model.h`. Host-compiled C "
        f"model matches scikit-learn on {m['c_agreement_train']:.2%} of training and "
        f"{m['c_agreement_test']:.2%} of test windows; the test metrics above use the C predictions. "
        "Flash/RAM and timing on the MCU: `ml/footprint.py --port <port>`.", "",
        "## Most important features", "",
        "| Feature | Importance |", "|---|---|"] + [f"| `{n}` | {v} |" for n, v in m["top_features"]] + [
        "", "## Versions", "", "| Tool | Version |", "|---|---|"] + \
        [f"| {k} | {v} |" for k, v in r["versions"].items()] + [""]
    with open(path, "w") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    raise SystemExit(main())
