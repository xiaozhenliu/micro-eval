# Decision & Caveats

::: tip Where you are in the decision loop
The **Decision** is the final output of the loop: a guarded conclusion linked to its evidence. See [Design System](./design-system#three-design-tensions) for why `inconclusive` is a valid answer.
:::

After a run completes, micro-eval writes a **DecisionReport** that asks whether the candidate improved on the baseline. Automatic comparisons use task-level validator pass rates and always report `confidence: low`; the verdict is not a statistical significance claim.

## Requirements for Automatic Comparison

A comparison needs exactly one configuration with `role: baseline` and one with `role: candidate`. Roles are recorded at planning time and are never inferred from list order. The run also preserves the evaluation contract used to make the decision, so later recomputation can use the recorded inputs.

Set `evaluation.decision_threshold` to a value in `(0, 1]` and use `required_evaluators: [validator]` for automatic comparison. For every task, both configurations must meet `min_repetitions` under the selected denominator policy and have auditable machine evidence. A null threshold, missing contract or roles, missing evidence, insufficient repetitions, or an incomplete run produces `inconclusive`. A contract requiring evaluators other than only `validator` produces `needs_human_review`.

`include_failed` counts completed error and timeout results in the denominator. `exclude_failed` keeps results with `passed` or `failed` status; it excludes execution errors and timeouts, not failed expectations.

## Task-Level Directions

For each task, micro-eval computes:

```text
delta = candidate_pass_rate - baseline_pass_rate
```

| Condition | Task direction |
|---|---|
| `delta >= decision_threshold` | `improved` |
| `delta <= -decision_threshold` | `regressed` |
| Otherwise | `unchanged` |

The overall verdict follows those task directions after the protection gates pass:

| Verdict | Meaning |
|---|---|
| `improved` | At least one task improves and none regress. |
| `regressed` | At least one task regresses and none improve. |
| `mixed` | Some tasks improve and others regress. |
| `inconclusive` | All tasks are unchanged, or the comparison requirements are unmet. |
| `not_comparable` | A cell snapshot gate reports a start mismatch (or `fail`), the two columns ran under different isolation caveats, more than one configuration dimension differs without being declared in `evaluation.tested_dimensions`, or baseline and candidate task sets differ. |
| `needs_human_review` | The evaluation contract requires a non-validator evaluator. |

A snapshot mismatch, differing isolation notes, or too many differing dimensions (see below) take precedence over a cancelled-run conclusion. Otherwise, cancelled runs are `inconclusive` and summarize only the completed cells. Adding repetitions cannot repair a missing role, threshold, contract, or snapshot mismatch; inspect the recorded reason before rerunning.

## Reading the DecisionReport

The report is stored in `.micro-eval/runs/<run-id>/decision.json` and embedded in `run.json.decision`. This excerpt illustrates the comparison shape:

```json
{
  "verdict": "improved",
  "confidence": "low",
  "evaluation_refs": ["eval-baseline-1", "eval-candidate-1"],
  "evidence_refs": ["evidence-baseline-1", "evidence-candidate-1"],
  "caveats": ["low sample size for repair: repetitions < 3"],
  "aggregation": {
    "per_configuration": {
      "baseline": {"n_cells": 2, "pass_rate": 0.5},
      "candidate": {"n_cells": 2, "pass_rate": 1.0}
    }
  },
  "comparison": {
    "baseline_configuration_id": "baseline",
    "candidate_configuration_id": "candidate",
    "decision_threshold": 0.1,
    "tasks": [{
      "task_id": "repair",
      "baseline_sample_count": 2,
      "candidate_sample_count": 2,
      "baseline_pass_rate": 0.5,
      "candidate_pass_rate": 1.0,
      "delta": 0.5,
      "direction": "improved"
    }]
  }
}
```

The `comparison.tasks` entries also carry cell, evaluation, evidence, artifact, and trace references. References are identifiers for recorded evidence, not arbitrary filesystem paths. `comparison` may be `null` when the gates prevent a comparison.

## Which Dimensions Differ

Besides the per-cell start check, the decision records how many configuration dimensions differ between the baseline and candidate columns in `decision.comparability`:

```json
"comparability": {
  "status": "comparable",
  "differing_dimensions": ["subject"],
  "tested_dimensions": null
}
```

The dimensions are `harness`, `model`, `params`, `subject` (the mounted skill content) and `environment`. When the two columns use different harnesses, `model` and `params` are folded into one `agent` dimension. Today every column with an `agent.command` is a custom harness: the `harness` digest covers the whole `agent` section (command, env, timeout, input and output mode) and `parameters`, and `model` and `params` are not computed separately. Names, roles and `repetitions` are never dimensions.

| Differing dimensions | Effect |
|---|---|
| none | Still decided as usual, with the caveat `no configuration dimension differs; differences reflect run-to-run variance` (an A/A run). |
| one | Decided as usual. |
| more than one | `not_comparable` with every differing dimension listed, unless all of them are listed in `evaluation.tested_dimensions`; then the decision is made and a caveat says the multi-dimension comparison is intentional. |

Declare an intentional multi-dimension comparison in `eval.yaml`:

```yaml
evaluation:
  tested_dimensions: [agent, subject]
```

Accepted names are `harness`, `model`, `params`, `agent`, `subject` and `environment`. A declared dimension that did not actually differ only adds a caveat. The status is `legacy` for runs recorded before this feature (no `same_start_snapshot.dimension_digests`): they keep their previous conclusion and get the caveat `run predates per-dimension comparability; only same-start checks applied`. The result is computed only from `run.json`, so voting on a run again never changes it. An unintended sandbox downgrade is not a dimension difference; it is still handled by the isolation rule above. The conclusion card and the blind comparison reveal page show the differing dimensions, and explain why a `not_comparable` run cannot be concluded.

## Caveats and Confidence

`caveats` is a list of strings. Read it together with each cell's `snapshot_gate_result`; caveats do not apply a numeric confidence score or progressively lower a `high` starting confidence. Current automatic reports always use `low`.

| Recorded condition | Effect |
|---|---|
| Snapshot gate mismatch | `not_comparable`; inspect the cell's mismatch fields and caveats. |
| Snapshot gate warning with caveats only (OS sandbox or remote sandbox notes, cleanup failure) | A normal verdict; the caveats stay in the decision and confidence stays `low`. If the two columns carry different isolation notes (for example only one fell back from `os_policy` to `logical`), the run is `not_comparable`; cleanup failure and other post-run notes never block. |
| More than one dimension differs and not all are in `evaluation.tested_dimensions` | `not_comparable`; change one dimension at a time, or declare `evaluation.tested_dimensions`. |
| Missing roles or persisted comparison contract | `inconclusive`; supply explicit roles and rerun with a complete contract. |
| `decision_threshold_not_set` | `inconclusive`; set a threshold before asking for an automatic winner. |
| `min_repetitions_not_met:<task>` | `inconclusive`; meet the required count on both sides of that task. |
| `machine_evidence_missing:<task>` | `inconclusive`; inspect validator/evidence records. |
| Fewer than three samples on either side | A low-sample caveat; comparison remains possible if `min_repetitions` is met. |
| `budget_exceeded: N/M cells not executed` | `inconclusive`; the run stopped on `evaluation.budget.budget_usd`. A second caveat lists the not-executed cell ids (at most 20, then "and K more"). A `budget_cost_unknown` caveat says how many executed cells had no known cost, so the budget check may have been low. |
| `execution_failure_counted:<task>` | Errors or timeouts contributed to the denominator; inspect their artifacts. |
| Configuration drift or mixed run-level isolation | Retained as context; inspect the actual cell gates before making a direct comparison. |

OS policy and remote providers record their remaining limitations as snapshot caveats. Those warnings may prevent an automatic comparable verdict even when all task checks pass. Remote SDK contract tests do not establish live cloud isolation.

## Inspecting Evidence

The Web UI shows the verdict, task deltas, caveats, and result cells. Open a cell to inspect its evaluations and the referenced artifacts or traces. From the CLI, inspect the persisted record:

```bash
micro-eval report --run <run-id> --format json | jq '.decision'
micro-eval report --run <run-id> --format json | jq '.decision.comparison.tasks'
micro-eval report --run <run-id> --format json | jq '.results[].snapshot_gate_result'
```

When a run is `not_comparable`, its raw observations remain available, but they do not establish a controlled baseline/candidate improvement. Align workspace refs, inputs, setup, and effective isolation, inspect cleanup warnings, and rerun.

## Next Steps

- [Workspace Isolation](/guide/workspace-isolation) — provider boundaries and same-start evidence
- [Configuration](/guide/configuration#evaluation) — comparison settings
