# TMEM106B Neuron Aligner

Longitudinal neuron identity uses **488 only**. The **561/mCherry channel**
supports phenotype measurement after identity and ROI geometry have been fixed.

The current review snapshot adds portable software verification, inspectable
processing stages, fixed longitudinal display limits and a manual-review export
gate. It preserves the historical candidate atlas and registered crops.

## Install from a reviewed source revision

Start with the [workstation continuation guide](docs/guides/WORKSTATION_CONTINUATION.md)
to retrieve and check the exact GitHub revision. The
[researcher quickstart](docs/guides/RESEARCHER_WORKFLOW.md) covers generated
controls and the separate authorized acquisition, 488 review and export routes.
The [offline bundle fallback](docs/guides/BIOWULF_TRANSFER.md) requires the
handoff's exact prerequisite commit, which may be on a public feature branch.

### Try the installed toolkit

From the verified checkout, install in a Python 3.10+ environment and run
the demo in a new directory outside the checkout:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
# Use python -m pip install '.[nd2]' instead if you need the ND2 decoder.
demo_root=$(mktemp -d "${TMPDIR:-/tmp}/tmem-demo.XXXXXXXX")
cd "$demo_root"
tmem-align --help
tmem-align demo --out generated-evidence
tmem-align verify generated-evidence
tmem-align fate-readiness --generated --out generated-fate
tmem-align researcher --help
```

Open `generated-evidence/START_HERE.html` locally and keep its relative
files together. The demo and fate example are software controls, not
biological outcomes. `verify` checks files against the delivered manifest;
obtain the manifest from a trusted source.

| Task | Installed command |
|---|---|
| Inventory saved records or local headers | `tmem-align catalog --help` |
| Check the original-tile intake without decoding pixels | `tmem-align preflight-well --help` |
| Trace reviewed original ND2 tiles | `tmem-align trace-original-nd2-well --help` (requires the `nd2` extra to decode real ND2s) |
| Assemble reviewed placements and align assembled visits | `tmem-align assemble-well --help`, `tmem-align register-assembled --help` |
| Package and verify a local evidence folder | `tmem-align package-evidence --help`, `tmem-align verify --help` |
| Export a generated 488 nuclear-candidate roster | `tmem-align researcher export-roster --help` |
| Prepare or export an authorized historical packet | `tmem-align researcher prepare-admission --help`, `tmem-align researcher export-admission --help` |
| Check or compare admitted 488 metadata | `tmem-align researcher preflight --help`, `tmem-align researcher run --help` |

The native cropped whole-well frames are **not** inputs to the historical
physical-field bridge. The bridge and exact-source comparison require
an explicit trusted `--source-root` when run from a wheel. Nuclear candidates
are not soma tracks, frozen production links or accepted identities. The
separate curated workflow owns independent review and accepted export.

### Trace reviewed original ND2 tiles

Use the [original ND2 field template](configs/original_nd2_well.template.json)
to prepare a manifest from independently approved source hashes, indexed
selectors, placement geometry and detector-specific calibration. Install
the `nd2` extra to examine real ND2 headers or decode pixels. Use new
external directories for receipts:

```bash
tmem-align trace-original-nd2-well --help
tmem-align trace-original-nd2-well --manifest well.json --out contract-check --validate-only
tmem-align trace-original-nd2-well --manifest well.json --out header-check --validate-only --check-headers
```

The contract-only check does not decode pixels. An assembled image is not
an original tile. A generated decoder fixture verifies the software route,
not authentic acquisition geometry or instrument coverage.

### Further verification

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

Read [the implementation and scope guide](docs/audit_v1/IMPLEMENTATION.md).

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

Use the approved experimental design to establish independent replicates
and comparable observations. Individual neurons within a well do not
increase the number of independent biological replicates. Historical
reference labels do not constitute renewed approval or current acceptance.

Punctate and diffuse mCherry are a computational phenotype decomposition. They
do not establish rupture, fibrils, or another specific mechanism.

## Data policy

Public source includes reusable methods and explicitly generated software
controls, not unpublished microscopy, measurements or review results.
Follow the [source-only release checklist](docs/guides/SOURCE_ONLY_RELEASE.md)
for staged verification and for keeping authentic outputs outside Git.
