# TMEM106B Neuron Aligner

## Install and open the generated example

For a clean wheel installation, synthetic smoke test, and a second-device
handoff, see the [workstation continuation guide](docs/guides/WORKSTATION_CONTINUATION.md).

Use the supplied private wheel with Python 3.10 or newer. This build was
verified on macOS arm64 with Python 3.12.16.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install /path/to/tmem_neuron_aligner-0.1.2rc1-py3-none-any.whl
tmem-align --help
tmem-align demo --out "Generated evidence"
tmem-align verify "Generated evidence"
open "Generated evidence/START_HERE.html"
```

Open `START_HERE.html` directly in a delivered browser folder. Keep its
relative files together. Viewing requires no Python or server.
`tmem-align verify` checks available bytes against the supplied manifest.
Obtain that manifest from the trusted delivery.

The demo corrects a fixed detector fixture, assembles four overlapping tiles
at each of two visits, aligns the generated 488 plane, and measures a separate
one-frame ownership fixture. Generated labels and signed measurements are
software controls. The separate generated fate-readiness example does not
supply biological outcomes or fit a model.

| Task | Installed command |
|---|---|
| Read saved acquisition records | `tmem-align catalog --roster historical.csv --roster irune.csv --out catalog` |
| Screen a dated custodian return | Add `--returns returns.json` to the roster catalog. Match exact source keys, SHA-256, selector and frame UID where stored. A match sends only that row for authority and geometry review. |
| Inspect local headers | `tmem-align catalog --root /path/to/input --out header-inventory`. Use the `nd2` extra for ND2. The optional legacy declarations have a February pilot-specific scope. |
| Check a February original-tile intake | `tmem-align preflight-well well.json --out preflight`. Validates the contract and SHA-256 without decoding image pixels. |
| Trace reviewed original ND2 tiles | `tmem-align trace-original-nd2-well --help`. Includes hash-only and header-only checks, detector correction, assembly and anchored registration. |
| Assemble one explicitly extracted well and visit | `tmem-align assemble-well --help`. Uses the legacy reviewed three-channel CYX input and explicit integer YX geometry. |
| Register assembled visits | `tmem-align register-assembled --help`. The anchored 488 path keeps the existing QC and rejects incomplete support. Legacy `register-well` retains its documented refusal. |
| Publish or verify a byte-pinned browser folder | `tmem-align package-evidence plan.json --out evidence`, then `tmem-align verify evidence`. |
| Screen fate readiness | `tmem-align fate-readiness --generated --out generated-fate`. Use `--help` for externally pinned metadata. |

The Python API includes `tmem_align.catalog.catalog_rosters`,
`tmem_align.well_intake.preflight_well`, `tmem_align.audit_v1.stitching.assemble_well`,
`tmem_align.register.register_translation`, `tmem_align.native.measurements.measure_regions`,
`tmem_align.demo.run_demo`, `tmem_align.delivery.package_evidence` and
`tmem_align.delivery.verify_evidence`.

A delivery plan has schema `tmem.evidence_plan.v1`, entrypoint
`START_HERE.html`, and a `files` list. Each file has a relative destination
`path`, a local `source`, `size_bytes`, `sha256`, and `source_id`. The
published manifest retains relative locations and source identifiers.
`--resume` on demo or publication verifies a completed result against its
original binding. An interrupted or changed folder fails verification and
remains available for diagnosis. Use a fresh output directory for a new attempt.

### Original ND2 whole-well trace

Install the optional decoder with
`python -m pip install '/path/to/tmem_neuron_aligner-0.1.2rc1-py3-none-any.whl[nd2]'`.
Use the [reviewed input template](configs/original_nd2_well.template.json)
as a field list. Replace its placeholders with original source hashes,
explicit P/T/Z selectors and a reviewed source-channel permutation. Supply
the nine declared visits, the complete original position roster, common
detector-aligned integer YX placement and detector-specific dark/flat arrays.

```bash
tmem-align trace-original-nd2-well --manifest well.json --out contract-check --validate-only
tmem-align trace-original-nd2-well --manifest well.json --out header-check --validate-only --check-headers
tmem-align trace-original-nd2-well --manifest well.json --out reviewed-run
tmem-align trace-original-nd2-well --manifest well.json --out reviewed-run --resume
```

Contract-only preflight needs no ND2 decoder. Header checking is optional in
validate-only mode and mandatory before processing. Resume verifies a
finalized run against its exact manifest, source hashes, package code,
dependencies and outputs. Interrupted runs retain their receipts and files.
Use a separate new output directory for an authorized rerun.

The packaged contract covers the historical three-channel acquisition. An
assembled image is ineligible as an original tile input. The generated
processing fixture injects a decoder boundary into the installed test
process. Its known shifts and correction arrays verify the workflow and axis
selections, with authentic reader and independent geometry validation
remaining separate. Fiji, Slurm and experimental segmentation weights are
outside the local demo and wheel build.

Longitudinal neuron identity uses **488 only**. The **561/mCherry channel**
supports phenotype measurement after identity and ROI geometry have been fixed.

The current review snapshot adds portable software verification, inspectable
processing stages, fixed longitudinal display limits and a manual-review export
gate. It preserves the historical candidate atlas and registered crops.

## Current instructions

The [November 3 Terminal continuation](docs/eod_completion/STATUS.md) adds
strict original-ND2 observation guards, a well-tracing entry point, executable
SVG/PNG workflow graphics and a source-bound stress packet. Its
[runbook](docs/eod_completion/RUNBOOK.md) runs affected unit and integration
checks before optional original-image diagnostics. Scientific readiness remains
separate from successful software execution.

The [October 27 processing-stage guide](docs/diagnostics_20261027/PIPELINE_GUIDE.md)
documents numerical outputs and fixed-LUT previews from the actual preprocessing,
registration, soma tracking, segmentation, consensus and phenotype functions.
Each recorded step saves its pixels or mask, parameters, purpose and fingerprints.
Registered-track diagnostics preserve stored geometry and label missing historical
IC/stitching/alignment evidence explicitly. LUT-derived boxes are viewing proposals.

Run unit checks followed by production integration and affected regression tests:

```bash
PYTHONPATH=src:. python scripts/verify_stage_pipeline.py --out /path/to/new-verification
```

The verification report records actual results and blocks success on failures,
missing dependencies or skipped required tests. Its known-truth image example
tests software behavior. Real diagnostic reports and biological improvement
require their own source images and evidence; completion does not approve tracks.

The [Friday analysis and collaborator handoff](docs/friday_completion_20261023/README.md)
adds evidence-checked matched-well summaries and clearly labeled synthetic
figure examples. Actual biological comparisons still require accepted data
from the matched wells and the current review decisions. The completed Mac
baseline is preserved as prior verification; only new additions were retested.

Read [the implementation and scope guide](docs/audit_v1/IMPLEMENTATION.md).
An extracted Claire handoff has top-level `CLAIRE_README.md` and `index.html`
with exact environment, verification, review and return commands. These are the
authoritative handoff instructions. A Git checkout is unnecessary for its runner.

Current entry points:

- [Portable verification](scripts/run_claire_verification.py)
- [Review workspace generation](scripts/build_review_workspace.py)
- [Manual-review metric export](scripts/export_reviewed_metrics.py)
- [Stage diagnostics](scripts/run_tmem_audit.py)
- [Production intermediate traces](scripts/trace_tmem_pipeline.py)
- [Unit-to-integration verification](scripts/verify_stage_pipeline.py)
- [Explicit-coordinate well assembly](scripts/assemble_tmem_well.py)
- [Whole-well longitudinal registration](scripts/register_tmem_well.py)

## Scientific scope

The handoff includes three candidate examples across nine visits each:
`J05_N015`, `N05_N011`, and the known multi-neuron exclusion `F05_N025`.
Historical positive-reference labels do not constitute renewed approval.
All three are from TMEM106B wells and cannot establish a control comparison.

The biological replicate structure is three matched well pairs: E05/F05,
I05/J05, and M05/N05. Individual neurons provide measurements within wells and
do not increase the number of independent biological replicates.

Punctate and diffuse mCherry are a computational phenotype decomposition. They
do not establish rupture, fibrils, or another specific mechanism.

## Data policy

Large ND2 images, registered TIFF stacks, and MP4 reviews remain in the data
layer. The source and handoff contain code, configuration, compact fixtures,
diagnostics, exact fingerprints and clearly labeled verification evidence.
Original acquisition tile geometry and independently reviewed physical
calibration require their supporting inputs.
