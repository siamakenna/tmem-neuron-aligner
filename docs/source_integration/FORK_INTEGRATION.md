# Public-fork measurement source integration

This is a source-only integration from `petercla0119/tmem-neuron-aligner` at commit
`2fb962890ab53f017e1dbecf599c83e3d63bc02e`, into the verified upstream base
`36cc9830a7f662efcd3b35995c47e2bb4aba8e24`. Exact original Git blob IDs, local
file hashes and adaptations are recorded in `FORK_ORIGINS.json`.

The fork's four analysis modules are byte-identical imports. Eight scripts live
under `tools/longitudinal_counts/`, avoiding collisions with existing root scripts.
Six upstream test files live under `tests/longitudinal_counts/`; their script
lookups follow the relocated files. No existing production function, package
initializer, entrypoint, test or science/QC parameter is replaced.

## Scope boundary

These are opt-in standalone population-measurement tools. They are not connected
to the durable queue or adopted as the NIH workflow. The historical full-plate
profile is exactly 96 wells, experimental days 5–17 (13 acquisitions), 2× block
averaging and day-6 normalization. It is **not** a default for the separately
configured 14-visit NIH workflow. NIH visit count, inventory, geometry, source
binding, calibration, QC, segmentation and tracking remain governed by their
existing production source/configuration and gates.

The pure `add_baseline_changes` API retains the fork's day-6 default and its
recorded first-observation fallback for a missing baseline. CLI processing
requires an explicit baseline, days, wells and scale; the baseline must belong
to the selected days. A partial run can still expose the API's fallback while
the selected baseline has not been processed. Reports record the actual
`baseline_day`; do not treat a fallback as an acquired day-6 measurement.

Full-plate postprocessing remains specialized to the historical fork layout,
including its condition palette, well roster, 100-ms exposure checks, image crop
sizes and completeness assertions. Each specialized command requires the explicit
`--profile fork-13day-scale2-day6` flag. This flag identifies a layout; it does not
establish model validity, biological labels, physical whole-well coverage,
tracking, survival, accepted identities or completed science. Real-data operation
of these imported tools remains unvalidated in this integration. Use existing NIH
production entrypoints for the NIH workflow.

No real plate map, source manifest, image, model/checkpoint, measured result,
private provenance or Mac-specific path is included. Historical sensitivity
numbers and an individual-well result comment were removed from report text.
Reported numbers must come from the supplied runtime artifacts.

## Measurement contracts

- Channels are CYX, in the explicit order 488 nm then 561 nm. Block averages trim
  bottom/right remainders; a block containing zero padding is excluded.
- Quantitative green/red remain in camera units (ADU). Segmentation receives a
  green copy, protecting saved pixels from in-place model normalization.
- Field integrals use the original-pixel area factor `scale**2`; physical area
  also requires supplied, independently valid `pixel_um` metadata. Nuclear
  centroids refer to original-image pixel centers; masks remain reduced.
- Nuclear mNG is the equal-weight average of per-nucleus means, distinct from
  the pooled nuclear-pixel mean. Negative background-corrected values remain
  negative. Empty-nucleus/zero-denominator results remain missing where defined.
- Spatial tiles conserve valid area and assign each complete object once by
  centroid. Coordinate tiles are nested measurements, not independent biological
  replicates or evidence of correspondence across visits.

The adapted report verifies saved green means against a recorded `green_mean_raw`
measurement rather than inferring camera units from an arbitrary brightness
threshold. It marks completion false before verification, so failure cannot leave
an old successful completion marker active. Old fork caches without this column
are not compatible: use a new output root, preserving the originals.

## Explicit runtime inputs

`run_longitudinal_counts.py` requires `--input`, `--output`, `--wells`, `--days`,
`--scale` (1, 2 or 4), `--baseline-day` and `--model-config`. ND2 and Cellpose are
imported only when their respective functionality is actually used; no model is
downloaded. Segmentation still uses the fork's declared `PARAMETERS` and requires
an independently selected compatible runtime/model. Cellpose and GPU execution
are not validated by the software fixture.

A runtime model-config JSON has exactly two fields:

```json
{
  "weights_path": "existing_checkpoint_file",
  "weights_sha256": "<independently_verified_64_lowercase_hex_characters>"
}
```

A relative checkpoint path resolves against the config file's directory. The
checkpoint must already exist and match the supplied SHA256. No checkpoint path,
checkpoint hash or config containing user paths is bundled. Config fingerprints
include baseline and model-config identity to refuse incompatible cache reuse.

`run_plate_counts.py` additionally requires `--input-manifest` and the historical
profile flag. The manifest is a runtime JSON array of `well`, integer `day`,
`relative_path` and `size_bytes` entries. It must cover exactly the historical
96×13 roster without duplicates. Absolute paths, parent traversal and symlink
escapes are rejected. Paths and sizes are checked; **these checks do not verify
image-content hashes** or replace existing source-binding gates.

`--preflight-only` checks that manifest and local checkpoint without importing
torch, loading a model or launching segmentation. Processing checks GPU
availability. A smoke test runs one historical well/day with its baseline
explicitly set to that day, in a distinct smoke directory. All subprocess calls
use the relocated sibling scripts. The old `handoff/` and user-home checkpoint
assumptions were removed. `rebase_counts_baseline.py` imports sibling plotting
code and calls the sibling verifier; no ND2 or Cellpose import is needed to
recompute existing measurements.

Read usage without running science:

```bash
PYTHONPATH=src python tools/longitudinal_counts/run_plate_counts.py --help
PYTHONPATH=src python tools/longitudinal_counts/run_longitudinal_counts.py --help
```

Keep real runtime configurations, manifests and outputs outside Git. The
full-plate report builders accept a runtime plate map; this integration supplies
no map or biological label assignment.

## Dependencies and reproducibility

`tools/longitudinal_counts/FROZEN_REFERENCE_requirements-lock.txt` is the fork's
unchanged **57-version historical reference**. It is provenance, not a supported
cross-platform environment or an automatically installed lock. It is not wired
into `pyproject.toml`, the NIH environment or CI. Resolve/verify a compatible
scientific runtime separately before model work. Some source uses Python 3.11
APIs; the scoped CI job uses Python 3.11.

CI installs only NumPy, pandas, SciPy, scikit-image, matplotlib and pytest. It
runs all imported contracts plus a generated fixture with:

```bash
PYTHONPATH=src python -m pytest --import-mode=importlib -q tests/longitudinal_counts
```

The tests do not request networks, model weights, GPU, NIH files or ND2 inputs.
Dependency installation itself requires an available package index/cache.
Inventory tests inject a fake ND2 reader at the library boundary. The explicitly
labelled generated fixture exercises the actual imported preprocessing,
measurement, archive, baseline, nuclear, tile and report code with tiny arrays
and a test-only existing-mask provider; it does not validate segmentation.
It checks arithmetic/conservation, unit preservation, endpoint output,
completion and tamper refusal. It is not biological evidence.

Local validation and dependency limitations are reported in the implementation
receipt and main evidence ledger; a prepared CI workflow is not a completed CI
run. No cohort processing, GPU job, deployment or scientific conclusion is
claimed by this source integration.
