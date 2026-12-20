#ifndef MODEL_BENCH_H
#define MODEL_BENCH_H

/* `model` CLI command: model info, and `model bench [reps]` which times features,
 * classifier and baseline on the reference window (DWT cycles, scheduler suspended
 * per repetition) and prints the features for the host parity check (ml/footprint.py). */
void model_print_info(void);
void model_bench(unsigned reps);

#endif /* MODEL_BENCH_H */
