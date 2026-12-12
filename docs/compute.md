# Configure the simulation host

The workbench runs on your workstation. It can dispatch simulation locally on an x86-64 Linux RTX machine or over SSH to one. The runtime targets Isaac Sim `6.0.0.1`, Python 3.12 and PhysX. Set up the NVIDIA driver, Linux bubblewrap, FFmpeg, and Python 3.12 with pip and venv support first. On Debian or Ubuntu the separate python3.12-venv package supplies ensurepip. Confirm the compute account can reach the PyTorch, PyPI and NVIDIA indexes using its normal proxy settings when needed. See the [NVIDIA installation guide](https://docs.isaacsim.omniverse.nvidia.com/6.0.0/installation/install_python.html) and [driver requirements](https://docs.isaacsim.omniverse.nvidia.com/6.0.0/installation/requirements.html).

## Choose the deployment

| Setup | Where each part runs |
| --- | --- |
| Workstation and your own GPU server | Run the workbench and your signed-in Codex CLI on the workstation. Run Isaac Sim, the asset library and jobs on your Linux RTX server. |
| One Linux RTX workstation | Install both parts on that workstation and select **Workspace host**. |
| macOS workstation | Run the workbench and Codex on the Mac. Use a Linux RTX host for simulation, rendering and robot execution. |

## Set up from the browser

1. Run `npm ci` and `npm start`. The first launch opens **Workspace settings** automatically. Open it later through **Settings** in the toolbar.
2. Choose a workspace and compute location. For SSH, add your host alias to `~/.ssh/config`, check its host key, and enable key login. Use **Check SSH connection** and **Check workspace and Codex**.
3. Fill in an existing compute Python path and run **Check compute and GPUs**. Select the intended GPU from the measured list. Save a draft. To install a missing Isaac Sim environment, select the draft, choose **Isaac Sim environment**, supply an unused directory and the host's Python 3.12 path, and acknowledge the upstream license. Take the new interpreter from the completed receipt and run the compute check again.
4. To install a separate Codex CLI, select **Codex CLI** and enter a version and a new destination. Take the installed entry from the receipt and sign in with that CLI on the Studio host.
5. Save the final draft, activate it, and restart Studio when idle. Read the current port in the settings if you changed it. The installation receipts persist across restarts.

The checks read connections, versions, GPU memory and catalogs. The **Verify new environment** action uses a selected GPU, a peak memory reservation and an existing frozen Franka package for the numerical and Isaac Sim checks. Run a separate representative task to verify the robots and task conditions you intend to use.

## Configure manually in the terminal

1. Set up a host alias in `~/.ssh/config` and verify `ssh -o BatchMode=yes simulation-host true`. Use the SSH account that will own the data and jobs.
2. Install Isaac Sim in an isolated Python environment on that host. Choose a writable project data root with room for immutable scene revisions and video. Optional pre-existing asset catalogs can be referenced through a read-only `legacyRoot`. An unset `legacyRoot` resolves to `asset-library` inside the project data root.
3. Copy `studio.config.example.json` to `studio.config.json` and edit the SSH alias and absolute paths for `remoteRoot` and `remotePython`. Set `codexBinary` if the executable is outside the workstation's command search path. Set `codexModel` only if your account uses an explicit model.
4. Query the compute GPU with `nvidia-smi --query-gpu=index,uuid,memory.free --format=csv`. For rendering and execution, set `remoteGpu` to an object with the measured integer `index` and the corresponding `uuid`. Use a GPU that has been assigned to your workload. On shared hosts, check free memory and coordinate reservations with other users before adding jobs.
5. Restart the workbench and run `npm run scene -- health`. The health command verifies the SSH, Python and worker dispatch path. Build a scene and run a recorded robot task to verify the simulator and your robot resources.

For a single Linux workstation, set `runtimeMode` to `local` and use local absolute paths as `remoteRoot` and `remotePython`. For a separate compute host, set `runtimeMode` to `ssh` and use absolute paths on the SSH host.

Install and sign in to Codex on the machine that starts Studio. Use the same OS account for both. Run `codex login status` and `codex app-server --help` to check the installation. Studio launches the CLI through `codexBinary`, defaulting to `codex` on the command search path. An omitted `codexModel` uses the CLI's default. The released workbench connects to the native app server and uses its skill, local tool and subagent capabilities.

## Install the delivery readers

For full generation, install the CPU readers on the Linux compute host before starting a project. Unpack the public source there and run the following from its top directory. Set `STUDIO_DATA` to the same absolute path you configured as `remoteRoot`. The installer uses the system Python 3.12 and pip (22.3 or later), verifies the Harbor and robomimic sources, and checks imports using the same interpreter and paths as the receiver. The first installation needs access to PyPI, GitHub and the PyTorch CPU wheel hosts.

```sh
python3.12 setup/install_delivery_readers.py "$STUDIO_DATA"
python3.12 setup/install_delivery_readers.py "$STUDIO_DATA" --check
```

The installer creates `envs/delivery-readers-v1` and `tools/delivery-readers-v1` under that data root. On an existing installation, run the check alone. A failed installation retains its files for diagnosis. Move the incomplete reader directories aside before a clean retry. The generator uses these readers for ATIF, LeRobot and HDF5. [Delivery contract](../skills/scene-generation/references/delivery.md)

## Storage and cache maintenance

New jobs return the complete result in the top-level `result` field. The terminal event carries `resultSha256`, the SHA-256 of the job's `result.json`. Older jobs may also have a result inside the event. Use the top-level result when reading either format.

On the Linux compute host, run the following from the Studio source directory with `STUDIO_DATA` set to the configured data root. The first command reports eligible allocated bytes. The second checks eligibility again before reclaiming private Kit caches.

```sh
python3.12 -m runtime.cache_maintenance "$STUDIO_DATA"
python3.12 -m runtime.cache_maintenance "$STUDIO_DATA" --apply
```

Each invocation inspects only the direct `jobs/` directory of the supplied root. Both workbench and standalone evaluation jobs are supported. The worker retries a busy cleanup after exit. Missing ownership evidence, live references, unknown cache entries and published data prevent removal. Keep the job receipts, source trees, original frames, recordings and resumable transfers.

Matching immutable previews and published scene dependencies can share disk blocks with later frozen versions and delivery files through hard links. Treat frozen files as read-only. Make independent copies before editing. Each path remains readable when another link is removed. Compare physical allocation by counting each inode once across the whole data root.

## Optional runtime components

- **Robot and scene assets.** Follow the [asset setup guide](assets.md) for individual imports, a searchable library and robot packages.
- **Numerical planning.** The included cuRobo integration expects the exact revision in [requirements-motion.txt](../requirements-motion.txt), the SDK Warp distribution, and a verified local `runtime/motion-dependencies.json`. This file identifies the interpreter, actual loaded library paths, dependency byte hashes and ABI. The workbench includes it in the frozen runtime packet when present. Check planning capability in `health` before selecting this backend. The lab's machine-specific profile is excluded. The [native compatibility probe](../tests/probe_motion_backend.py) can characterize a prepared local profile. It records the compatibility checks and source identity on the target compute host.

## Batch generation

Run `npm run batch -- examples/batch.json --check` to validate the [sample manifest](../examples/batch.json) offline. Omit `--check` to start the workbench and submit real requests. The batch uses the normal workspace, Codex configuration and compute host. To use a separate workspace, pass `--config /absolute/path/to/config.json` with its own workspace root and port. Open the printed address to review progress, approvals and system waits.

| Manifest field | Meaning |
| --- | --- |
| `batchId`, `tasks` | Each task has a unique `id`, a `prompt` and an optional `title`. Use letters, digits, underscores or hyphens for IDs. Keep the full list and original prompts when resuming. |
| `requiredOutputs` | Defaults to all three products. Use `["generation","evaluation"]` for scenes and environments. Start data-only collection from an existing environment in its own project. |
| `maxActiveGenerations` | Positive limit on simultaneous generation sessions for this batch. Compute jobs use the existing GPU admission mechanism. |
| `taskIds` | Optional subset to launch in manifest order. Existing jobs continue. |
| `acceptedDeliveries` | Optional target across the full manifest, including previously accepted tasks outside the launch subset. Without a target, every selected task must be accepted. In-flight generations reserve places against the target. |
| `gpuPeakMiB` | Optional object with positive integer peaks for `prepare`, `build`, `observe`, `rollout` and `consume`. Supply measured or conservative peaks for your workload. Missing entries inherit the host settings. Explicit caller overrides take precedence. |

The command publishes a summary in `.state/batch-<batchId>.json` under the workspace, including project IDs, current status and delivery references. Restart with the same command after an interruption. Studio reads the projects and current delivery receipts to reconstruct progress. Only a completed generation with a current accepted receipt counts. A reported system wait can resume when one of its named jobs returns a new result, all jobs have ended and the normal session checks pass. Other system waits stay visible for investigation. Failed or cancelled generations retain their records. The command exits with a nonzero status if the selected queue finishes below target.

## Multi-GPU collection and diagnostics

List the authorized device indices and UUIDs in `gpuDevices`. With multiple eligible devices configured, an ordinary native job can try the configured candidates at indices 0, 1 and 2 against the shared memory ledger. Explicit reproduction requests keep their assigned device. Device 3 retains its explicit opt-in policy. A batch host can set a measured peak for a workload while passing the caller's options through. [Batch host example](../examples/batch_host.mjs)

The accepted request is saved in `request.json`; `worker-request.json` identifies the worker's actual device. `gpu-memory.json` records the sampled worker/descendant high-water mark (MiB) on that UUID. Read it alongside the camera and robot configuration using `npm run --silent scene -- compute-info PROJECT JOB`. A missing measurement stays unknown. Short-lived peaks can fall between samples. Supported new rollout workers seal their outputs, release the GPU reservation on exit, and hand the candidate to CPU verification before publication. When available, `sdk-startup.json` reports a lower bound on shader wait from the actual SDK log.

To withdraw a queued job for a new GPU admission decision, use its original IDs while Studio is running.

```sh
npm run scene -- tool job '{"projectId":"PROJECT","generationId":"GENERATION","jobId":"JOB","action":"cancel_before_start"}'
```

Check the returned state. A started worker or verification attempt continues. Only a confirmed cancellation permits a deliberate new attempt with a fresh request ID. If the connection drops, query the original job. This operation does not resubmit the task.
