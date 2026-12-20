/*
 * Golden-vector replay (M6). The host (ml/replay.py) streams 200-sample windows
 * over the console; the MCU runs the same feature code and classifier as the
 * product and sends back its features and probabilities. Runs in the CLI task.
 *
 *   host:  "replay"              MCU: "replay: ready, window 200 samples ..."
 *   host:  "S,ax,ay,az,gx,gy,gz,als,ps,ir" x 200; after every 10th, MCU: "replay: +<count>"
 *   host:  "W"                   MCU: "R,<n>,<class>,<p0..p3 x 1e6>,<cycles>,<f0..f25>"
 *   host:  "Q" (or 10 s silence) MCU: "replay: done, <n> windows"
 */
#ifndef REPLAY_H
#define REPLAY_H

void replay_run(void);

#endif /* REPLAY_H */
