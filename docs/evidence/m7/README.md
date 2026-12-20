# M7 evidence: system tests

Nothing in this folder is a test result yet. The tests run only after the dataset is frozen and the model is trained (test plan P1–P3), on a committed build with the trained model.

| File | What |
|---|---|
| `<test>-<date>-<time>.log` | Raw console of one run of `ml/system_test.py`, exactly as the board sent it |
| `<test>-<date>-<time>.json` | That run's conditions, trial list (kept and redone attempts), operator answers and prompt times |
| `results.md`, `results.json` | Written by `ml/analyze_tests.py` from the files above. Never edited by hand |
| `t7-checklist.md` | T7 privacy, safety and accessibility checklist, filled in by the tester |
| `defects/` | Defects found while preparing the tests, with their evidence and fix |

The plan, the definitions and the pass criteria are in [../../05-test-plan.md](../../05-test-plan.md). Failed and repeated runs stay here and are counted. Runs made with `--simulate` (tool checks with forced classifier outputs) are never written here.
