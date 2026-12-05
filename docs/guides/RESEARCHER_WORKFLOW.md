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

The CLI accepts only the exact internally generated fixture and never reads
an external plane. The checked pure `build_observation(request, plane_bytes)`
interface accepts `SOURCE_BOUND_488` with `fixture: null` and an explicitly
selected numeric YX NPY payload only after the caller has separately secured
scope-specific pixel authorization. It does not authenticate that authority,
prove the selector's physical site, attest detections or create frozen links.
Authentic CLI pixel ingress is not available. A file digest does not grant
permission, and the comparison clearance below does not authorize preparing
new image planes.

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
