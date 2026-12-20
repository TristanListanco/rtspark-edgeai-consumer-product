# ml/

| Script | Purpose |
|---|---|
| `capture.py` | record one labeled session from the board (see `data/PROTOCOL.md`) |
| `dataset_status.py` | quick count of sessions / independent windows per class and split from the manifest |
| `dataset.py` | shared definitions: labels, session plan and split, trim/window/hop, file readers, freeze check |
| `check_dataset.py` | M4 cleaning: file/manifest/split checks and rule-based window exclusions (`--write` saves them) |
| `freeze_dataset.py` | freeze the dataset into `data/FREEZE.json` before training (`--verify` re-checks the hashes) |
| `features.py` | the 26 integer features of [docs/03-feature-spec.md](../docs/03-feature-spec.md) (same as `src/model/features.c`) |
| `test_features.py` | compiles the C features on the host and checks they are bit-identical to Python |
| `train.py` | M5: threshold baseline, model selection by leave-one-session-out CV, held-out test, C export |
| `model_export.py` | scikit-learn tree/forest to C via emlearn, with integer-exact thresholds |
| `check_export.py` | seeded check that the exported C model agrees with scikit-learn, with and without the threshold fix (`docs/evidence/m5/check-export.log`) |
| `footprint.py` | firmware flash/RAM per component and on-MCU timing (`model bench`); worst-case spike; reference window |
| `replay.py` | M6 golden vectors: streams windows to the board's `replay` mode, compares the MCU's features and predictions with Python's (`--source test` uses `docs/evidence/m5/golden.csv` from `train.py`; `--source bench [--worst-case]` works before training) |
| `m6_check.py` | M6 integration check on the board: decision table with forced classifier outputs, fault injection (SENSOR FAULT within 2 s, no prediction), flash log read-back, heap/stack/timing limits |
| `system_test.py` | M7 test runner (`trials`, `soak`, `faults`, `readlog`, `storage`): board-cued trials, raw console log + conditions to `docs/evidence/m7/`; refuses a `-dirty` or placeholder build; `--simulate` for tool checks only, into a scratch folder |
| `analyze_tests.py` | M7 results from the raw logs only (`results.md`, `results.json`): confusion matrix, expected vs observed responses, latency percentiles, memory, soak, offline, faults, storage, and the vote/threshold comparison (I1, I2) recomputed from the logged per-window outputs |

Python 3.12 pipeline: capture, features, baseline, training, export to C.

```sh
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r ml/requirements.txt
```

Edit top-level deps in `requirements.in`, then regenerate the pins:
`uv pip compile ml/requirements.in -o ml/requirements.txt --python-version 3.12`

Note: emlearn 0.23 tree models take `int16_t` features, so quantize features before export (M5).
