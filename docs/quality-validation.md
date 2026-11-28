# Multi-room layouts and rubric validation

RC3 publishes the later authoring and independent-review instructions for open floor space, together with the evaluated rubric sources and the offline blind-validation tools. RC2 already supplied cutaway views, `runtime.rubric_helpers`, frozen rubric context and the `rubric-audit` command. The release keeps the existing review receipt and task-defined scoring interface.

## Reviewing open space

Inspect a whole-home overhead view of the current frozen revision alongside room entrance views. Use disclosed cutaways for roofs or enclosures when necessary. Trace how people enter, move between activity groups, reach work surfaces and use moving parts. Describe the boundaries of a conspicuous empty patch and consider whether tightening one boundary or rearranging furniture would harm an actual use or the requested style. The independent reviewer records a significant unexplained patch in the existing issues and returns `needs_changes`. Keep justified open floor space. Doorway clearance answers a local question about a doorway.

The following comparisons use the largest axis-aligned square inside the measured interior wall rectangle that clears the plan bounds of major standing furnishings. Rug and loose task-piece footprints are excluded in the living-room measure. The study separately checked the M08 debris area against the rug. In that case the nearest plan-bounds gap changed from 0.948 m to 0.618 m. These static measurements describe individual revisions. A smaller square alone cannot establish better quality, safe motion or successful robot execution.

| Measured room | Largest clear square side, before → after | Door clearance, before → after |
| --- | ---: | ---: |
| M02 kitchen | 3.605 → 2.578 m | 1.410 → 1.474 m |
| M03 living room | 3.010 → 1.830 m | 1.580 → 1.717 m |
| M08 living room | 3.595 → 2.728 m | 1.295 → 1.192 m |

Recompute the six square sizes from the included [measured rectangles](../examples/layout_review/recorded-plans.json):

```sh
python examples/layout_review/measure.py examples/layout_review/recorded-plans.json
```

## Diagnosing a grading error

Check object identity, required order, actual support, contact and release against the user's task. Give the grader a legitimate positive near a decision boundary and a negative with the same terminal pose but a missing necessary event. Use time-window pose drift for settling where appropriate and bound contact connectivity to the participating tool and targets. Check that a valid completion can reach `True`. Unavailable evidence can yield `None`. Use the [scoring API and review guidance](../skills/scene-generation/references/api.md#writing-and-reviewing-task-specific-success-conditions) and `npm run --silent scene -- rubric-audit PROJECT EPISODE` for an immutable recorded episode.

### What was measured

The first group selects seven tasks with earlier false negatives. The second uses four held-out tasks with controlled physical sequences. RC3 reran both versions on those same 24 recorded inputs with independent labels and matching fact digests. The third result uses one frozen scoring program across two real robot installations (Franka Panda and UR10e), with two release and two interference cases. Its four binary decisions matched the labels. One UR10e interference run had a separate end-frame contact diagnostic fail after the contact had separated.

| Group | Version | Valid / all | TP / TN | FP / FN | Unknown / errors | Correct / all |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Previously missed tasks | Previous | 41/42 | 2 / 27 | 0 / 12 | 1 / 0 | 29/42 |
| Previously missed tasks | Revised | 36/42 | 10 / 23 | 1 / 2 | 6 / 0 | 33/42 |
| Held-out physical fixtures | Previous | 20/24 | 6 / 14 | 0 / 0 | 4 / 0 | 20/24 |
| Held-out physical fixtures | Revised | 24/24 | 7 / 16 | 0 / 1 | 0 / 0 | 23/24 |
| Two robot installations | Revised | 4/4 | 2 / 2 | 0 / 0 | 0 / 0 | 4/4 |

For the 42-case diagnostic, conditional FNR fell from 12/14 (85.71%) to 2/12 (16.67%). Coverage also fell and one legacy held case became a false positive. Two tool-transfer positives were still missed. For the 24-case cohort, all 16 labelled negatives were rejected and one of eight positives was missed. Results describe these cohorts. The historical 35% FNR refers to a separate 120-sequence study. Compare cohorts separately and report unknowns along with conditional rates. [Machine-readable counts](../examples/rubric_validation/reported-counts.json)

## Running the public tools

From a source checkout with the test dependencies installed:

```sh
python -m tests.run_suite tests.test_layout_review tests.test_rubric_validation_harness tests.test_scoring_candidates
node --test tests/layout-review.test.mjs tests/rubric-contract.test.mjs tests/rubric-audit.test.mjs
```

The [candidate directory](../examples/rubric_validation/candidates) contains eleven frozen scoring sources from these comparisons. The seven diagnostic tasks and the revised H04 also include their task-local synthetic regression suites. Use these as inspection examples. Production tasks still author their own scoring rules. The source hashes identify the evaluated candidates, including their remaining failures.

To export an author's blind input, supply a reference JSON list with `id` and `originalTaskText`, a metadata directory with `TASK/manifest.json`, and a geometry directory with `TASK.json` from the same revision. Use a fresh output directory. The exporter selects original wording, bindings, object paths, geometry and I/O, checks the permitted fields, and writes digest receipts. Give the author access only to the blind bundle and public scoring contract, then freeze the candidate source before examining labels or held-out sequences.

```sh
python examples/rubric_validation/blind_bundle.py TASK blind-input \
  --reference reference.json --metadata frozen-metadata --geometry frozen-geometry
python examples/rubric_validation/replay_evaluator.py rubrics.py task.json cases.json > replay.json
python examples/rubric_validation/metrics.py replay.json
```

For replay, `cases.json` can contain `{"cases":[{"taskId":"TASK","caseId":"sample","truth":true,"recordDirectory":"episode"}]}`. Supply the frozen task object and pass each source dependency with `--helper`. The offline evaluator runs **trusted local scoring code** in a fresh child process for each case. A child process has the invoking user's filesystem permissions. For generated code requiring the Studio sandbox, use the managed `rubric-audit` path. The evaluator keeps unknowns and execution errors separate, checks supplied label digests, and never infers truth from a planned role. Use `paired_metrics` for matching task/case identities, truth and available fact digests. Historical recordings, machine configuration and private author/reviewer sessions are external to this source package.
