# Recording and delivery in v0.1.0-rc2

The recorder reuses its normalized physical measurements when assembling scoring facts. Graders receive a private copy. The public fact reader continues to return detached values. Existing scripts can open each episode's `transitions.jsonl` at its original path. A grouped commit synchronizes each lane's trajectory and temporary index, replaces that lane's index, synchronizes its directory, and then accepts the score. Training readers use the committed boundary in `records.json`.

The release also includes revision-scoped job coordination, memory-based GPU admission and worker sampling, recoverable verification of sealed rollout candidates, tiled camera and batched joint/body helpers, derived-cache reclamation, and export helpers for immutable prefixes, shared RGB frames and resumable delivery staging. See the [authoring API](../skills/scene-generation/references/api.md#diagnostics-and-recovery) and [delivery guide](../skills/scene-generation/references/delivery.md#exporting-long-recordings).

## Measured scope

| Workload | Result |
| --- | ---: |
| Same-process recording crossover, original vs. optimized fact construction | 34.76 → 37.61 control steps/s |
| Two groups of 32, counterbalanced serial vs. overlapped publication | 43.62 → 59.41 control steps/s |
| Uninterrupted two-group recording with concurrent frozen-reader checks | 61.81 control steps/s |
| Same run including setup, sealing and independent final readback | 47.45 control steps/s |

The two-group runs replayed four physically executed 1,014-step inputs through 64 independent recorders on one shared rotational ext4 disk. All 20 full windows of the sustained run were below its design target of 71.11 steps/s. These are recording-service measurements. A separate four-lane online simulation with the optimized recorder measured 2.84 steps/s through final training readback. The normal collection path retains its existing publication order; two-group scheduling is an opt-in qualification tool.

## Running the two-group qualification

Use a Linux recording environment with the project's simulator dependencies, NumPy, Pillow, imageio, imageio-ffmpeg, and FFprobe on PATH. Supply a compatible frozen reader snapshot and an independent verification directory on the disk under test. The probe expects four real, completed joint-only inputs with 1,014 control cycles, four physics steps per cycle and two 160×120 RGB cameras sampled at 5 Hz. The clock qualification uses a 20.28 s scoring horizon and a 21 s execution allowance. Private recordings and simulator assets are supplied by the operator.

Under `DATA/verification/pipeline-two-RUN/`, place a checkout of this release in `snapshot/`, four complete episode directories in `source/episodes/lane-0` through `lane-3`, their successful physical qualification receipt in `source/qualification.json`, and their frozen contract in `source/input-contract.json`. The contract contains `io`, the recorded `task`, and `grade` with its recorded source reference, digest, helper digests and source files. Keep the original observations, frames, videos, trajectory and index together. The fixture requires a single rubric source without helper files. The old reader runs in a separate interpreter process with its own import path.

```sh
export EMBODIEDSTUDIO_READER_SNAPSHOT=/path/to/frozen-reader-snapshot
export PYTHONPATH="$PWD/snapshot"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 PYTHONHASHSEED=17
for trial in forward reverse sustained; do
  python -BP snapshot/tests/probe_two_group_service.py --root "$PWD" --trial "$trial" || exit 1
done
python -BP snapshot/tests/probe_two_group_recovery.py "$PWD"
```

Start in a new verification directory with at least 40 GiB free. The probe creates independent outputs for each trial. In the counterbalanced runs, each 50-cycle window switches between serial and overlapping service. In the sustained run the two groups advance continuously. Inspect each trial's `result.json`, `trace.json`, and training-reader receipts. The recovery fixture kills only its own writer, verifies the committed prefixes using the frozen reader and retries the known missing final step. Recovery of a live physics world or a power failure requires a separate test.

For a portable qualification input, `input-contract.json` has the shape `{"io": ..., "task": ..., "grade": ...}`. The grade's `sourceFiles[sourceRef]` must hash to its frozen SHA-256. Each lane's initial snapshot and camera contract come from its own `records.json`. The source receipt must report a successful real execution. The concurrent reader checks both sealed inputs and growing output prefixes. The final reader validates all 64 episodes and their media. Run `python -m unittest tests.test_two_group_service` to exercise the scheduling invariants without these physical inputs.
