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
| `footprint.py` | firmware flash/RAM per component and on-MCU timing (`model bench`); worst-case spike; reference window |

Python 3.12 pipeline: capture, features, baseline, training, export to C.

```sh
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r ml/requirements.txt
```

Edit top-level deps in `requirements.in`, then regenerate the pins:
`uv pip compile ml/requirements.in -o ml/requirements.txt --python-version 3.12`

Note: emlearn 0.23 tree models take `int16_t` features, so quantize features before export (M5).
