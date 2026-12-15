# From acquisition to reviewed neuronal trajectories

## Try it without research data

From an installed toolkit, use `tmem-align demo --out "$NEW_DEMO"`, then
`tmem-align verify "$NEW_DEMO"`. Open `START_HERE.html` in that directory.
`tmem-align fate-readiness --generated --out "$NEW_FATE_DEMO"` exercises a
separate screening workflow; it does not fit a model or infer neuron fate.

From the checkout root, activate the project Python 3.12 environment.
See [Biowulf setup](BIOWULF_SETUP.md) for the pinned dependencies. Use the
source from this checkout, including when the environment has not installed
the package in editable mode:

```bash
export PYTHONPATH="$PWD/src"
python -B scripts/researcher_workflow.py --help
DEMO_ROOT="$(mktemp -d)"
DEMO_ROOT="$(cd "$DEMO_ROOT" && pwd -P)"
python -B scripts/researcher_workflow.py demo --out "$DEMO_ROOT/demo"
```

Open `demo/diagnostics/benchmark_manifest.json` for graph summaries and
`demo/diagnostics/association_outcomes.json` for candidate decisions.
`METHOD_COMPARISON.csv` and `MULTIWELL_SYNTHETIC_RESULTS.csv` in that same
directory use known invented truth. This is a metadata software demo, not
an acquisition, authorization, raw-image run, or biological validation.

## Export a generated 488 nuclear roster

Use a private directory outside the source checkout. This example writes the
complete v1 request for a native synthetic plane and pins its exact JSON and
NPY bytes. Run it with the installed wheel's Python:

```bash
cd /absolute/path/to/your/private-scratch
python - <<'PY'
import hashlib, io, json
from pathlib import Path
import numpy as np
from tmem_align.native.roster import fixture_plane_bytes
from tmem_align.native.segmentation import segmentation_array_sha256

def sha(data):
    return hashlib.sha256(data).hexdigest()

plane = fixture_plane_bytes("two_nuclei")
request = {
    "schema_version": "tmem.nuclear_roster_request.v1",
    "evidence_type": "SOFTWARE_FIXTURE_ONLY",
    "fixture": "two_nuclei",
    "well": "E05", "site_or_scope": "fixture-site", "day": 8,
    "status": "observed", "identity_channel": "488", "coordinate_space": "native",
    "original": {
        "id": "fixture-original", "frame_id": "fixture-native", "sha256": sha(plane),
        "acquisition_id": "fixture-acquisition", "shape_yx": [48, 56],
        "selector": "series=NA;scene=NA;position=0;t=NA;z=NA;c=2",
    },
    "registered": None, "transform": None, "registration_qc": "missing",
    "calibration": {"status": "not_applied", "receipt_sha256": None},
    "plane": {
        "file_sha256": sha(plane),
        "array_sha256": segmentation_array_sha256(np.load(io.BytesIO(plane), allow_pickle=False)),
    },
    "segmentation": {},
}
payload = json.dumps(request, sort_keys=True).encode("utf-8")
with Path("fixture-request.json").open("xb") as output:
    output.write(payload)
print(sha(payload))  # Replay this digest as REQUEST_SHA below.
PY
tmem-align researcher export-roster --request fixture-request.json \
  --expected-request-sha256 "$REQUEST_SHA" --out generated-nuclear-roster
```

`labels.npy` and `nuclear_roster.json` describe every **detector-retained
nucleus** in the plane, not identified neurons, tracked somas or a cell census.
The receipt records the backend/settings, exclusions, stable IDs and flags.
Centroids are row/column; `bbox_yxyx` is half-open. For a genuine observed-zero
fixture use `empty` in both places. A `missing` request carries null fixture,
source, transform and plane with `registration_qc: missing`; a `failed` request
can retain its original binding but cannot supply a mask, transform or
registered geometry and records `fail` or `unclear` QC. Neither is
`OBSERVED_EMPTY`.

For an already registered physical field, the `registered` object has `id`,
`frame_id`, `sha256`, `shape_yx` and selector
`series=NA;scene=NA;position=NA;t=NA;z=NA;c=2`. Pair it with the original and
the [exact sparse frame transform](SPARSE_TRACKING_BENCHMARK.md#input-contract)
between their immutable frame IDs, retaining the original YX shape and the
recorded signed translation. The roster measures the supplied destination
plane as is; no transform is applied twice. The `registered_draft` contains
sparse-compatible candidates (`x_px` is column, `y_px` is row) but is
incomplete until independently attested. A cropped native whole-well result
cannot be converted into a PR15 field roster by naming it registered.

The `export-roster` command remains generated-fixture-only. The separate
local workflow below requires purpose-specific input approval. A file digest
does not grant permission, and the comparison clearance below does not
authorize preparing new image planes.

### Export a locally authorized 488 nuclear roster

1. An independent acquisition-side producer extracts the selected 488 plane
   as a contiguous numeric YX `.npy` without pickle. Use the request fields
   above with `evidence_type: SOURCE_BOUND_488` and `fixture: null`. Supply the
   original acquisition ID, original file digest, physical well/site/day, and
   exact original selector (terminal `c=` is the producer-confirmed 488
   index, not a fixed number). Supply the exact plane file digest and array
   digest from `segmentation_array_sha256`. Native requests carry no remap;
   for registered requests bind the exact original and uncropped registered
   field, signed transform, matching YX shape and registered selector above.
   Declare calibration as `applied`, `not_applied` or `unknown`. If applied,
   bind the exact calibration receipt in the request and in the file roles.
2. The producer provides a separate JSON receipt referencing the exact
   request bytes. Example structure only (the digest placeholder is not valid
   input; paths and sizes are invented):

   ```json
   {
     "schema_version": "tmem.local_488_roster_producer.v1",
     "producer_ref": "example-producer-001",
     "request_sha256": "<exact-request-sha256>",
     "original_488_index": 1,
     "files": {
       "original": {"path": "original/example.nd2", "size_bytes": 2048},
       "registered": null,
       "plane": {"path": "extracted/example.npy", "size_bytes": 5504},
       "calibration_receipt": null
     }
   }
   ```

   Each required role has exactly `path` and `size_bytes`. Paths are
   relative to the explicit data root, not the working directory; links,
   traversal, URL locators and nonregular files are refused. Original
   `.nd2`/`.npy` and registered `.npy`/`.npy.gz` files are hashed, never
   decoded (8 GiB per file). Only the exact selected `.npy` is decoded
   (up to 4,194,304 pixels); calibration receipts use bounded `.json`. The
   baseline algorithm is unchanged. No implicit extraction, tiling,
   registration, Cellpose, model downloads or reporter input.
3. The authorized data custodian provides approval for these exact request
   and producer bytes and separately communicates the clearance file digest.
   The approval JSON has exactly:

   ```json
   {
     "schema_version": "tmem.local_488_roster_clearance.v1",
     "purpose": "LOCAL_488_NUCLEAR_ROSTER_ONLY",
     "decision": "APPROVED",
     "authority_ref": "example-custodian-001",
     "request_sha256": "<exact-request-sha256>",
     "producer_receipt_sha256": "<exact-producer-receipt-sha256>"
   }
   ```

   Metadata files must be bounded (64 KiB), regular, JSON without duplicate
   keys or nonfinite numbers. Use opaque, stable physical-site, acquisition,
   source, frame, transform evidence/assurance, producer and authority
   references, not paths or URLs: 1–128 ASCII characters, with a leading
   letter or digit and then letters, digits, dots, underscores, colons or
   hyphens. The software verifies exact byte locks, not an institutional
   grant, authority signature, calibration quality or independent derivation
   of the extracted channel. Do not self-issue approval to get past this gate.
4. Run locally with an explicit, nonblank data root and fresh destination
   outside the checkout and input directories. Replace
   `APPROVED_CLEARANCE_SHA` with the independently supplied digest, not one
   calculated from an unapproved local file:

   ```bash
   tmem-align researcher export-local-roster \
     --request request.json --producer-receipt producer.json \
     --clearance clearance.json --expected-clearance-sha256 "$APPROVED_CLEARANCE_SHA" \
     --data-root /path/to/approved/data --out /path/to/private/new-roster
   ```

For declared `missing` or `failed`, omit `--data-root` and set the four roles
and `original_488_index` to null. These dispositions write no mask and claim
no file verification. `OBSERVED_EMPTY` includes a verified zero-label mask
for an actual supplied plane. A complete export has `nuclear_roster.json`
and (if observed) its bound `labels.npy`; a directory without the manifest
is incomplete. The receipt records verified file roles, sizes and digests, not
source paths. A registered draft is not an independent roster or identity
attestation, and cannot supply frozen production links. Treat output as
private even when a source-only software release is cleared.

### Produce and replay a native 488 plane from original ND2

Use the installed `nd2` extra. Start with an independently reviewed original
physical field, not a stitched well, stored mosaic of unverified support,
projection, registered derivative, or an output reconstructed from filenames.
The producer reads one exact indexed selection and keeps its stored numeric
values unchanged. It never performs correction, calibration, or registration.
Finite positive XY detector voxel sizes, when reported by the decoder, are
metadata only and do not attest optical calibration.

Prepare a private data root with separate branches, for example
`originals/field.nd2` and an existing `work` directory for the new bundle.
Use a root and destinations outside Git, with no symbolic links. Supply a
reviewed selection JSON with these exact fields. The values below are invented
examples, including a noncanonical channel order. Replace the placeholder
digest and all example provenance with independently documented values; this
example is not itself an authorized acquisition.

```json
{
  "schema_version": "tmem.local_488_nd2_selection.v1",
  "well": "A01",
  "site_or_scope": "example-field",
  "day": 8,
  "site_evidence_ref": "example-reviewed-field",
  "channel_mapping_evidence_ref": "example-reviewed-channels",
  "producer_ref": "example-acquisition-producer",
  "support": "ORIGINAL_PHYSICAL_FIELD",
  "original": {
    "path": "originals/field.nd2",
    "size_bytes": 123456,
    "sha256": "<exact-original-file-sha256>",
    "id": "example-source",
    "frame_id": "example-native-frame",
    "acquisition_id": "example-acquisition"
  },
  "indices": {"position": 1, "time": 0, "z": 1},
  "header": {
    "axis_order": ["P", "Z", "C", "Y", "X"],
    "sizes": {"P": 2, "Z": 2, "C": 3, "Y": 48, "X": 56},
    "dtype": "uint16",
    "channel_names": ["raw-red", "raw-green", "raw-violet"],
    "is_rgb": false
  },
  "channel_map": {"405": "raw-violet", "561": "raw-red", "488": "raw-green"},
  "segmentation": {}
}
```

Indices are zero-based in this acquisition, not longitudinal day numbers.
A missing singleton P, T or Z axis requires index `0` and is recorded as
`NA` in the roster selector. Channel 488 is selected by its exact reviewed
label; the example derives index `1`. Require exact native header labels
and order, non-RGB three-channel YX data, supported numeric dtype, no more
than 100,000 possible P/T/Z combinations, and the existing roster bounds on
the source file and selected plane. Raw ND2 experiment loops must agree
with the reviewed axis order, lengths and stored sequence count. Duplicate
or unsupported loops are refused even when the decoder's summary hides them.
The decoder can load the packed channels
of that one frame internally. Only the selected 488 plane leaves the producer
and reporter pixels never inform a roster or identity decision. An all-zero
488 plane is refused because some ND2 decoders silently substitute zeros for
missing frames. A nonzero-background plane can still lead to an observed-empty
detector result.

The custodian supplies separate extraction authorization and communicates its
exact SHA-256 independently. The extraction/replay clearance JSON has exactly
`schema_version: "tmem.local_488_nd2_extraction_clearance.v1"`,
`purpose: "LOCAL_ND2_488_EXTRACTION_AND_REPLAY_ONLY"`, `decision: "APPROVED"`,
an opaque `authority_ref`, and `selection_sha256` over the exact selection
JSON. The software does not authenticate the authority, verify physical site
correspondence independently, or create an approval.

```bash
tmem-align researcher produce-local-488-plane \
  --selection "$REVIEWED_SELECTION" --extraction-clearance "$EXTRACTION_CLEARANCE" \
  --expected-extraction-clearance-sha256 "$EXTRACTION_CLEARANCE_SHA" \
  --data-root "$PRIVATE_DATA_ROOT" --out "$PRIVATE_DATA_ROOT/work/new-field"
tmem-align researcher verify-local-488-plane \
  --selection "$REVIEWED_SELECTION" --extraction-clearance "$EXTRACTION_CLEARANCE" \
  --expected-extraction-clearance-sha256 "$EXTRACTION_CLEARANCE_SHA" \
  --data-root "$PRIVATE_DATA_ROOT" --bundle "$PRIVATE_DATA_ROOT/work/new-field"
```

Replay is read-only: it rehashes the original, decodes the same indexed
selection again, then compares the exact plane, request, producer receipt
and completion bytes. Keep the bundle at its original root-relative
location. An extraction or replay result is reproducibility evidence,
not independent authorization or biological accuracy. A bundle without
`extraction.json` is incomplete; use a new destination rather than
overwriting it.

The bundle has the exact `request.json` and `producer.json` required by
`export-local-roster`. The roster analysis custodian reviews those exact
bytes and issues a **separate** roster-analysis clearance and independently
communicated digest. Use the same data root for the original and bundle,
and place the new roster output outside that root:

```bash
tmem-align researcher export-local-roster \
  --request "$PRIVATE_DATA_ROOT/work/new-field/request.json" \
  --producer-receipt "$PRIVATE_DATA_ROOT/work/new-field/producer.json" \
  --clearance "$ROSTER_CLEARANCE" --expected-clearance-sha256 "$ROSTER_CLEARANCE_SHA" \
  --data-root "$PRIVATE_DATA_ROOT" --out "$PRIVATE_ROSTER_OUTPUT"
```

## Choose your starting point

**Authorized original acquisitions.** Follow the [full acquisition runbook](../../tools/full_dataset_v2/README.md):
verify the source and environment, inventory original headers, authenticate
physical sites and exact selectors, run a bounded serial/two-worker pilot,
then run approved tasks and aggregate with input checksums. Inspect the
per-visit registered views, QC and 488 soma candidates. Batch processing on
Biowulf belongs inside a compute allocation, not on the login node. Candidate
exemplars are not a complete neuron roster. Brightfield extraction,
preprocessing and viewing are separate; registration, segmentation and
longitudinal tracking are explicitly unsupported for that route. A stored
mosaic does not establish physical whole-well coverage.

**Registered acquisition receipts (historical PR15 writer).** This route uses
exact uncropped physical-field CYX receipts, not the separate installed
native whole-well registration's cropped TCYX output. If the registered physical-field tasks
are complete, copy [the bridge profile](../../configs/registered_admission_export.example.json)
into private storage. Supply the manifest, completion/QC/remap receipts, exact
lineage, independent complete 488 detection roster, and recorded frozen
production dispositions. In the initial bridge only unprojected physical-field
series are supported. A one-neuron acquisition diagnostic cannot fill either
the roster or the production dispositions. If a source record is missing,
ask the custodian for it; don't fill it from names or images that look similar.

| Give the bridge | Request from the custodian |
|---|---|
| Manifest and three JSON receipts per selected task | `FIELD_MANIFEST_PRIVATE.json`, `COMPLETED.json`, `REGISTRATION_QC_PRIVATE.json`, and `CHANNEL_REMAPS_PRIVATE.json` for the same worker run, with expected SHA-256 values. |
| Lineage and reserved clearance reference | Exact indexed original/registered source IDs, paths, hashes and coordinate transforms; acquisition/site IDs, site and QC evidence references, and explicit dispositions for all nine scheduled visits. |
| Complete registered 488 roster | All competing detections per observed visit, bound to the exact registered 488 source, frame and SHA-256. An independently documented observed-empty roster is distinct from missing data. |
| Recorded frozen dispositions | The matching canonical population hash, production tracker/config digests, and explicit saved link, abstention or no-candidate dispositions. |

For the person preparing the receipt files:

- `tmem.registered_admission_lineage.v1` uses the [sparse input contract](SPARSE_TRACKING_BENCHMARK.md#input-contract)
  for `provenance`, `selection`, `sources`, and `groups`, but does not
  include detections in the frames. Add `experiment_id`, `plate_id`,
  `clearance_receipt_id`, and the observed `visits` from the
  [admission contract](COHORT_ADMISSION.md), without the authorization check.
  Its config SHA-256 is the manifest profile serialized as UTF-8 JSON with
  sorted keys and compact separators. Do not supply an approval in this sidecar.
- `tmem.registered_488_detection_roster.v1` has `schema_version` and `visits`.
  Each row has `well`, `site_or_scope`, `day`, `registered_source_id`,
  `registered_frame_id`, `registered_sha256`, `complete`, `receipt_ref`, and
  `detections` in sparse format. The receipt reference must match the verified
  `detection_roster` check in lineage.
- The production file is the existing sparse `baseline` object, not a new
  list of links or a single exemplar. Do not calculate it from the diagnostic run.

```bash
tmem-align researcher prepare-admission --config "$BRIDGE_PROFILE" --source-root "$TRUSTED_SOURCE" \
  --out "$NEW_CLEARANCE_REQUEST"
# The custodian reviews clearance-request.json and supplies a separate
# exact-use clearance file and its independently furnished expected SHA-256.
tmem-align researcher export-admission --config "$BRIDGE_PROFILE" --source-root "$TRUSTED_SOURCE" \
  --clearance "$WRITTEN_CLEARANCE" --expected-clearance-sha256 "$CLEARANCE_SHA256" \
  --out "$NEW_ADMISSION_PACKET"
WORKFLOW_PROFILE="$NEW_ADMISSION_PACKET/researcher-workflow.json"
```

The first command is not permission; the second cannot create permission.
Proceed only after the export succeeds and writes `completion.json`. The
bridge checks supplied metadata bindings and never opens the source
acquisition, registered frames, or annotated gallery. An admitted packet
enables diagnostics, not biological acceptance.

**Already curated, authorized 488 metadata.** Use the
[cohort admission contract](COHORT_ADMISSION.md) and the established authentic
adapter contract (`python scripts/run_phase6_tracking.py adapt --help`).
Request a canonical bundle with exact source lineage, acquisition and
physical site IDs, full selectors, registration QC, complete 488 detections
and matching recorded frozen-production dispositions. Request separate
Phase 3 admission evidence and exact-use written clearance for the same
sources, plus their independently supplied expected SHA-256 values. A digest
binds bytes; it does not prove a signer, physical observation, or permission.
At least two wells must have eligible pairs and the admitted-pair roster must
match geometry eligibility.

Copy [the example profile](../../configs/researcher_workflow.example.json) to a
private location, replace the paths and digest placeholders using the
authorized packet, then run:

```bash
tmem-align researcher preflight --config "$WORKFLOW_PROFILE" --source-root "$TRUSTED_SOURCE"
tmem-align researcher run --config "$WORKFLOW_PROFILE" --source-root "$TRUSTED_SOURCE" --out "$NEW_PRIVATE_OUTPUT"
```

Paths in the profile are resolved relative to the profile, not the terminal.
Explicit absolute paths are supported; no links, parent traversal, globs or
URLs. Use a new output directory outside the checkout and inputs. Preflight
writes nothing and does no tracking. The run rechecks admission and reports
agreement only. It does not read image locators, run the frozen tracker, or
enable affine rescue by default. Acquisition output alone cannot supply a
complete packet, and this diagnostic run does not produce the separate
curated v6 export inputs.

`TRUSTED_SOURCE` is an explicit absolute path to a checkout containing the
exact frozen writer/config/PR15 bytes needed by the command. The wheel never
guesses from the working directory or treats its version as proof of those
bytes. The checkout scripts remain available; when invoked from their own
recognized source layout they can bind that same checkout by default.

## Review, resolve and export

| State | What to do |
|---|---|
| QC exclusion | Check `visit_ledger.json`; retain the visit and reason outside matching. Missing is not neuronal death. |
| Pending or uncertain | Inspect `association_outcomes.json` and `track_hypotheses.json`. Treat links as hypotheses. Keep pending until a qualified reviewer inspects permitted source-bound 488 evidence. |
| Agreement only | Read `adapter_manifest.json`. Share `blinded_review_queue.json` separately from predictions with authorized reviewers. Agreement does not measure accuracy or accept identities. |
| Accepted-export eligible | Use only the separate v6 curated workflow after exact rendered-workspace and source fingerprints, independent decisions, known exclusions and automated QC all pass across nine visits. |

If an explicitly permitted, compatible source-bound 488 benchmark and gallery
already exist, the [offline diagnostic review utility](../../scripts/diagnostic_review.py)
can prepare a blank human review workspace and validate returned annotations:

```bash
python scripts/diagnostic_review.py prepare --benchmark "$BOUND_BENCHMARK" \
  --gallery "$BOUND_GALLERY" --workspace "$NEW_REVIEW_WORKSPACE"
python scripts/diagnostic_review.py validate --benchmark "$BOUND_BENCHMARK" \
  --gallery "$BOUND_GALLERY" --workspace "$NEW_REVIEW_WORKSPACE" \
  --annotations "$INDEPENDENT_DECISIONS" --out "$NEW_VALIDATION_JSON"
```

That utility does not export accepted metrics. Do not pass Phase 6 outcomes
or diagnostic annotations into the v6 exporter. Authorized users with the
separately curated v6 source, exact rendered review workspace, and independent
source-bound all-nine-visit decisions should follow the
[acceptance guide](../audit_v1/IMPLEMENTATION.md#7-acceptance-and-biological-inference).
Point to the exact workspace and identity/ROI decisions actually used during review:

```bash
python -B scripts/build_review_workspace.py --curated "$CURATED_INPUT" \
  --config "$CURATED_CONFIG" --out "$NEW_CURATED_WORKSPACE"
# Review the bound evidence, then supply the returned v6 decision file.
python -B scripts/export_reviewed_metrics.py --curated "$CURATED_INPUT" \
  --config "$CURATED_CONFIG" --workspace "$NEW_CURATED_WORKSPACE/review" \
  --reviews "$V6_DECISIONS" --out "$NEW_CURATED_EXPORT"
```

Only measure 561/mCherry after 488 identity and ROI ownership are fixed.
These examples do not approve real identities or validate an authentic
export.

## At the microscope

- Retain original acquisition bytes and exact file hashes; record visit
  timestamps and all channel/time/z selectors and any channel remapping.
- Log persistent physical site IDs, stage coordinates, orientation, and
  landmarks; record overlap and retain wider reference context when practical.
- Record objective, magnification, pixel scale, focus, illumination and
  calibration. Preserve missing and failed visits with their actual reasons.
