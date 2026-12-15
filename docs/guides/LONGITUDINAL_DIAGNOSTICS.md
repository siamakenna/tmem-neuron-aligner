# Private longitudinal 488 diagnostic

Use the existing Python environment from the isolated source copy. This workflow is **synthetic only**. It never opens a source image or runs production; authentic receipts are rejected even if well formed. The original sparse receipt remains the input schema. Do not reclassify authentic metadata as a fixture to bypass this gate.

```sh
work=$(mktemp -d)
python scripts/run_longitudinal_diagnostics.py --make-fixture "$work/fixture.json"
digest=$(shasum -a 256 "$work/fixture.json" | cut -d' ' -f1)
python scripts/run_longitudinal_diagnostics.py --input "$work/fixture.json" \
  --expected-input-sha256 "$digest" --out "$work/diagnostic"
```

Open the local `summary.html` in the new private output. It uses no network resources. `visit_coverage.csv` distinguishes missing, unrecorded, registration-blocked, detection-blocked and observed-empty visits. `association_outcomes.csv` joins arm statuses, reasons and graph flags by the exact well, scope, scheduled transition and source detection. `longitudinal_manifest.json` retains normalized input groups and sources (including coordinate and transform lineage), all adjacent pair coverage, outcome and alternative evidence, hypothesis fragments, versioned options, the exact receipt SHA-256, normalized population SHA-256, and code/config snapshots. Input bytes and normalized population are separate locks. The manifest is written last; reuse only complete, private outputs whose input and implementation/config digests match the intended run. Run changed inputs to a new directory. No output is overwritten.

| Arm | Behavior |
| --- | --- |
| A | Frozen production is unavailable on synthetic receipts. If an exact existing `FIXTURE_CONTROL_NOT_PRODUCTION` is supplied, it is reported as a non-production control, never relabeled as production. Missing A rows are unavailable, not negatives. |
| B | Existing sparse comparator, unchanged: 60 px Euclidean gate and 10 px ambiguity margin. |
| C | Diagnostic relative 488 XY vectors only. Consider passing destinations within 60 px and up to 4 nearest nonzero local vectors within 60 px per endpoint. Abstain on a tie at the neighborhood cutoff, fewer than two uniquely reciprocal vectors within 5 px residual, near ties between equal-support candidates (residual gap ≤2 px), or nonreciprocal source/destination preference. Report the top four alternatives and full in-gate count for evaluated anchors. Higher support is not a calibrated probability. |

All three arms are displayed against the same normalized anchor roster. Both endpoint visits and detections must pass shared QC for determinate comparisons. No future gap is bridged, and a later observation does not establish biological reappearance. C carries B's upstream blocked dispositions, distinguishes no candidate from insufficient support, and marks `NOT_EVALUATED` if an eligible nonempty pair exceeds 128 detections on either side or 12,000 candidate cells. These limits are in addition to the existing bounded sparse reader. C does not thin an over-budget roster.

Graph keys are `[well, scope, scheduled_day, detection_id]` and resolve to the normalized source groups. Each collision target suppresses all its incoming QC-compatible proposals in that arm's hypothesis graph; original proposals remain available for audit. Fragment summaries include observed eligible singletons for B/C, and only anchors with determinate fixture control and linked destinations for A. A full-nine proposal chain is a software hypothesis, not a track validated by human review. Agreement uses only shared-QC determinate rows and is null without such rows. Precision, recall, identity switches and biological loss are not evaluated. No production, 561, identity or ROI ownership changes are made.
