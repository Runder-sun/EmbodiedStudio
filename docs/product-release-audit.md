# Product parity review for RC4

The comparison baseline is RC3, commit `1a7e6c7`. RC4 covers the Studio workbench, generation skill, recorder, delivery tools and diagnostics for those products. The separate cross-system scene-comparison engine and its tests are outside this release. Studio's frozen task evaluator and independent output consumers remain available.

| Product capability | Status in RC3 | RC4 result or verification entry point |
| --- | --- | --- |
| Workspace/SSH installation, own Codex login, safe unconfigured UI | Released | Public configuration template, setup wizard and bilingual quickstarts retained |
| Preferred/local/online asset lookup, frozen material and preview reuse | Released | Added the portable [validation prompts](../examples/validation) for tabletop, room, multi-room and building-scale authoring |
| Generic GLB preview and visible USD geometry coverage | Runtime released, dedicated probes absent | Restored [preview conversion](../tests/probe_web_preview.py) and [source-to-export coverage](../tests/probe_preview_geometry_coverage.py) |
| Native initial state and material readback | Runtime released, CPU probes absent | Restored [independent initial-state write/read](../tests/probe_franka_initial_state.py) and [partial material checks](../tests/probe_franka_materials.py) with operator-supplied inputs |
| Multi-room overhead/entrance review and unexplained open space | Released | RC3 guidance and six measured footprint comparisons retained in [quality validation](quality-validation.md) |
| Rubric context, contact/pose helpers, unknowns, false positives and false negatives | Released | RC3's eleven frozen candidate sources, blind/replay tools and independent task-specific tests retained |
| Recorded controller replay and numerical motion diagnostics | Released | Added the saved `diagnosticRef` and file/clock lookup contract to the [API reference](../skills/scene-generation/references/api.md) |
| GPU memory admission, pin overrides, descendant samples and CPU verification after GPU exit | Runtime released, batch-host recipe and deployment details incomplete | [Batch adapter](../examples/batch_host.mjs) and regression cover automatic selection and explicit overrides; [compute guide](compute.md#multi-gpu-collection-and-diagnostics) describes requested vs actual devices and sampled peaks |
| Revision-scoped jobs, cursor/digest polling and verification retry | Released | Existing project, receipt and scope bindings preserved |
| Sealed snapshots, dependency/GLB reuse and private derived-cache reclamation | Released | Current source and lifecycle tests retained; cleanup decisions depend on process and publication ownership |
| Plain trajectory JSONL, packed arrays, per-step durable indexes and private scoring facts | Released | [Recording guide](recording-performance.md); a supplied original v3 fixture can now exercise the frozen v3 reader without bundling private trajectories |
| Single-group replay, phase timing and interrupted last-step recovery | Only the helper/reader or trace class was public | Restored the full recorder CLI, publication and preparation timing CLIs and the single-group recovery qualification; all use the public four-lane input contract and selected frozen reader |
| Batched joint/body state, tiled RGB and independent physical clocks | Released as qualification/support code | Existing batched helpers and GPU-admitted collection fixture retained |
| Interleaved two-group recording and live old readers | Released as opt-in qualification | Serial, overlap and sustained modes retained; the measured 61.81 steps/s remains below the 71.11 design target |
| Missing video products after a recovered recording | Record recovery released, video reconstruction tool absent | [Video repair probe](../tests/probe_recovered_video.py) verifies committed PNGs and decoded RGB against the uninterrupted qualification; retry preserves a matching video |
| Compact generation reports, frozen robot-setup bases and cross-version consumers | Readers released, authoring contract incomplete | Added v2/v3 sample reader calls, event references, base manifests and packed-array export details to the [delivery guide](../skills/scene-generation/references/delivery.md) |
| Same-source training views, digest witnesses, append-only preflight and resumable transfer | Released | Delivery guide now specifies the witness location, helper dependencies and final independent verification |
| Alternative index replacement and per-lane thread reuse | Benchmark alternatives | Existing publication and thread dispatch stay in the production recorder |

### Using the authoring fixtures

The JSON files in `examples/validation/` contain natural-language requests. Copy the `prompt` field for the scenario you want to run. Asset-library examples assume the named libraries are installed on the compute host. A request describes the intended result; actual build, execution and review receipts determine what the generator delivered.

### Verification scope

The portable recording entry points ran with eight lanes replaying 1,014 actual control steps each, with independent concurrent and final frozen-reader checks, 1,632 PNGs and 16 videos. Publication timing captured four durable-operation spans per committed row, and preparation timing captured all 1,014 groups. This qualifies the ports and committed boundaries. It does not constitute a new online throughput result.

The single-group test interrupted its own process at seven boundaries. Two independent lanes returned to the full committed terminal state in each case, including the case where only final index sealing was required. A second retry wrote neither trajectory nor index. Two videos were reconstructed from one recovered lane's PNGs; decoded RGB matched the corresponding uninterrupted outputs and a repeat kept their file identities.

Two new native preview scenes each exported all three visible render primitives with unchanged source digests. Franka initial-state output was independently reopened in a fresh CPU process. The partial-material fixture passed its checked fields and nine negative cases; emission and full BSDF equivalence remain outside that fixture's claim. See the [commands and prerequisites](recording-performance.md#single-group-phase-and-recovery-probes).
