# Sparse 488 tracking benchmark

This offline reader compares already calculated 488 detections. It does not read images or
videos, execute registration or template tracking, rerender a movie, adjudicate a neuron, or
change scientific output. A readable receipt and recorded hashes are not independent source
image authentication or confirmation that a declared candidate/ROI belongs to the same cell.

## Run

Use an existing Python environment and new destinations outside the checkout. The input must be
a plain local `.json` file, not a symlink. Fixture generation and benchmarking are separate:

```sh
python scripts/run_sparse_tracking_benchmark.py --make-fixture /private/work/fixture.json
shasum -a 256 /private/work/fixture.json
python scripts/run_sparse_tracking_benchmark.py --input /private/work/fixture.json \
  --expected-input-sha256 <digest-from-previous-command> --out /private/work/new-results \
  --max-distance-px 60 --ambiguity-margin-px 10
```

The fixture has invented metadata only: ordinary motion, out-of-gate drift, crowded conflicts,
and failed, missing, unrecorded and observed-empty visits. It has no production links, images or
independent reference labels. Omit `--make-fixture` and supply a verified, approved authentic
metadata receipt only when available. New directories/files use private permissions; unsafe,
existing or input-overlapping destinations are refused. Malformed input exits 2; unavailable
recorded baseline/reference evidence is a valid result. Keep outputs private: they retain exact
source IDs and may contain historical local paths or QC flags.

Library entry points in `tmem_align.audit_v1.sparse_tracking_benchmark` are `load_bundle`,
`validate_bundle`, `population_digest`, `compare`, `run`, `fixture_document`, and `make_fixture`.
`load_bundle` returns the normalized document. `compare` validates even direct dictionary inputs;
only `run` can record exact receipt file bytes and current checkout source hashes.

## Input contract

Strict JSON object with `schema_version="tmem.sparse_tracking_input.v1"`, `evidence_type`
(`SOFTWARE_FIXTURE_ONLY` or `AUTHENTIC_SOURCE_METADATA`), `provenance`, `selection`, `sources`,
`groups`, and optional `baseline`. Unknown keys (including reporter-derived features) are rejected.
Required fields unless noted below:

- `provenance`: `run_id,config_id,config_sha256,version,receipt_id`. SHA-256 is exactly 64 lowercase
  hex characters. `selection`: `case_ids` (exact group-case roster), `limits` (explicit scope text).
- Each `sources` entry: `id,sha256,channel,frame_id,shape_yx`, optionally opaque
  `path,selector,receipt_id,container_id`. Channel is string `488`. A source is keyed by exact
  `(id,frame_id)`, each occurrence binding to one group and visit. To distinguish stack timepoints
  on a common registered coordinate frame, use explicit per-observation IDs. For indexed stacks,
  declare a stable acquisition-scoped `container_id`, its common content hash, and an authoritative
  `selector` identifying the complete indexed observation (including relevant time, field, plane
  and channel). A declared container ID requires a selector. The exact tuple
  `(container_id, sha256, selector)` may bind to only one group and visit, across both original and
  registered roles. Different IDs or paths cannot override this binding. Same-visit lineage,
  distinct selectors within a stack, and the same selector in distinct acquisitions remain valid.
  The adapter compares selectors literally; it cannot authenticate their indexing, detect aliases
  under different container IDs or selector spellings, or infer indexed lineage when it is omitted.
  Paths are never followed. Image hashes are receipt-declared; `--expected-input-sha256` locks
  metadata bytes, not image bytes.
- Each `groups` entry: `well,site_or_scope,site_kind,case_id,difficulty,coordinate_frame,units,
  shape_yx,frames`. Well is `A01`–`P24`, exact group pair is unique, units `pixels`, shape positive
  integer `[y,x]`, and site kind `physical-site`, `stored-selector`, or `fixture`. An inferred
  site/coordinate conversion is not allowed. Give each group a specific registered common-frame
  identifier, not a generic label or a frame shared by another group.
- Each frame: `day,time_index,status,registration_qc,flags,detections`. Days are exactly the scheduled
  8/12/16/20/25/29/32/36/39 with corresponding zero-based index. `status` is `observed` or `missing`.
  A missing frame has no source or transform fields and has empty detections. Omitted scheduled
  rows are unrecorded, distinct from explicit missing or observed empty. QC is `pass`, `fail`,
  `unclear` or `missing`, flags an array of literal strings. Observed frames additionally require
  `original_source_id,original_frame_id,registered_source_id,registered_frame_id,transform`.
- Transform uses `tmem.spatial_transform.v1` fields `schema_version,source_frame,destination_frame,
  source_image_ids,destination_image_ids,source_shape_yx,destination_shape_yx,convention,units,matrix,
  evidence,assurance`. Endpoint ID arrays each contain exactly the corresponding observation ID.
  Explicit `COLUMN_HOMOGENEOUS_XY` affine matrix uses pixels, must be finite nonsingular 3×3 with
  bottom row `[0,0,1]`. A `frame_id` identifies a pixel coordinate system, not an image:
  equal endpoint frame IDs require the identity matrix even when their image IDs differ.
  The source pixel-center corners must project to finite values; this is a numeric check,
  not a requirement that every corner remain in bounds or a proof of physical overlap.
  Evidence and assurance are preserved as recorded declarations, never upgraded by this tool. Coordinates are
  already registered; the transform is **not** reapplied.
- Each detection: `detection_id,neuron_candidate_id,source_id,frame_id,x_px,y_px,channel,qc,flags`.
  Candidate and detection keys are unambiguous within each frame; exact stable candidate names may
  recur across visits without implying identity. The point is within half-open registered bounds.
  Optional `score` and `score_kind` must be supplied together and are recorded but unused in geometry.
  Reporter-derived score kinds are refused; opaque source identifiers and literal QC flags are not
  interpreted as features.
  Optional structural `roi` has `id,owner_neuron_candidate_id,source_id,frame_id,geometry_channel,
  sha256`; it must bind to its detection owner/source/frame and geometry channel `488`. No ROI
  pixels are read. Source/ROI declarations with incompatible reuse are refused.
- Optional `baseline`: `method` (`RECORDED_PRODUCTION` or `FIXTURE_CONTROL_NOT_PRODUCTION`),
  `implementation_sha256,config_sha256,population_sha256,links`, optional `provenance_id`.
  The `population_digest(document)` helper locks normalized sources/groups/detections and the evidence
  type, without baseline records. Each link has `well,site_or_scope,from_day,from_detection,to_day,
  status,to_detection,score,flags`. It must name an exact same-group consecutive scheduled transition.
  `status` is `PROPOSED`, `NO_CANDIDATE`, `ABSTAINED`, `QC_BLOCKED` or `MISSING`. Only a proposal
  has a nonnull valid destination; score may be null. Candidate IDs and missing reviews never fill
  a missing link. Recorded production on a software fixture is refused. The report separately records
  whether the declared production code/config hashes match the current frozen byte snapshot.
  Comparison refuses a declared production baseline whose hashes do not match the snapshot. A match
  does not authenticate recorded links or prove invocation arguments.

Input metadata is bounded to 16 MiB, at most 20 groups, nine frame declarations per group,
500 detections per frame and 5,000 total detections. Duplicate keys, nonfinite values and malformed
shapes/indices are rejected before the comparison. Isolated Unicode surrogates are rejected
before output creation; valid Unicode identifiers are preserved. Source, frame and detection order is canonical.

## Comparator and reading the results

Both observed frames must pass registration QC; both endpoints must pass detection QC. The comparator
tries only the next **scheduled** visit, without filling gaps or adapting the fixed distance gate.
Rank eligible destinations by Euclidean pixel distance. If two in-gate destinations are within the
ambiguity margin, or an in-gate competing source is within that margin of the candidate target,
abstain. A clear result is a proposal only. Distinguish no candidate from blocked/missing QC.

Every existing source detection before the final day has one output row; every group has eight
pair coverage rows even if there is no detection or no input. The denominator for agreement includes
only comparable explicit proposals or no-candidate statuses with compatible QC. Missing baseline
  rows are `UNAVAILABLE`, not no-candidate; unavailable agreement/accuracy is null (blank in CSV).
Many-to-one targets are counted before abstention and afterward; baseline conflicts remain visible.

`benchmark_manifest.json` retains raw receipt records, QC/pair coverage, hashes, exact fixed options,
case counts and source/config snapshots. `candidate_links.csv` and `baseline_vs_comparator.csv` are
stable CSVs with formula-like text escaped; exact strings remain in JSON. `comparison.md` summarizes
the four cases and limits. `tests_and_environment.txt` records wall time and platform peak RSS, not
a test run, fresh production timing or replay-stable fields. Independently recorded tests should be
referenced separately. No reference-based biological accuracy is produced by this adapter.
