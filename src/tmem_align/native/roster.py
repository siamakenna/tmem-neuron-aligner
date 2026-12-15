"""Bound 488 nuclear-candidate rosters; no pixel-file or model access in this API."""

import hashlib
import io
import json
import re

import numpy as np

from ..audit_v1 import registered_admission_export as bridge
from ..audit_v1 import sparse_tracking_benchmark as sparse
from .segmentation import (
    BASELINE_DEFAULTS,
    detections_from_labels,
    segment_nuclei,
    segmentation_array_sha256,
)

REQUEST_SCHEMA = "tmem.nuclear_roster_request.v1"
ROSTER_SCHEMA = "tmem.nuclear_observation_roster.v1"
FIXTURE = "SOFTWARE_FIXTURE_ONLY"
SOURCE_BOUND = "SOURCE_BOUND_488"
MAX_PIXELS = 4 * 1024 * 1024
MAX_BYTES = MAX_PIXELS * 8 + 4096
REQUEST_FIELDS = {
    "schema_version", "evidence_type", "fixture", "well", "site_or_scope", "day",
    "status", "identity_channel", "coordinate_space", "original", "registered",
    "transform", "registration_qc", "calibration", "plane", "segmentation",
}
SOURCE_FIELDS = {"id", "frame_id", "sha256", "shape_yx", "selector"}
SELECTOR = re.compile(
    r"series=(?:NA|0|[1-9][0-9]*);scene=(?:NA|0|[1-9][0-9]*);"
    r"position=(?:NA|0|[1-9][0-9]*);t=(?:NA|0|[1-9][0-9]*);"
    r"z=(?:NA|0|[1-9][0-9]*);c=(?:0|[1-9][0-9]*)"
)


class RosterError(ValueError):
    """A privacy-safe roster contract violation."""


def _need(condition, reason):
    if not condition:
        raise RosterError(reason)


def _fields(value, required, name):
    _need(isinstance(value, dict) and set(value) == required, f"Invalid {name} fields.")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _encoded(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _npy(array):
    stream = io.BytesIO()
    np.save(stream, array, allow_pickle=False)
    return stream.getvalue()


def fixture_plane_bytes(name):
    """Generate the complete built-in test plane; never read a source locator."""
    _need(name in ("two_nuclei", "empty"), "Select a built-in synthetic fixture.")
    array = np.zeros((48, 56), dtype=np.uint16)
    if name == "two_nuclei":
        array[5:15, 6:16] = 100
        array[25:36, 30:41] = 125
    return _npy(array)


def _shape(shape):
    return sparse._shape(shape) and shape[0] * shape[1] <= MAX_PIXELS


def _source(source, *, original):
    fields = SOURCE_FIELDS | ({"acquisition_id"} if original else set())
    _fields(source, fields, "source binding")
    _need(
        sparse._identifier(source["id"])
        and sparse._identifier(source["frame_id"])
        and sparse._digest(source["sha256"])
        and _shape(source["shape_yx"]),
        "Invalid source identity, SHA-256 or YX shape.",
    )
    _need(
        isinstance(source["selector"], str)
        and len(source["selector"]) <= 128
        and SELECTOR.fullmatch(source["selector"]) is not None,
        "An explicit original or registered indexed selector is required.",
    )
    if original:
        _need(sparse._identifier(source["acquisition_id"]), "Acquisition identity is required.")


def _checked_plane(payload, expected, shape):
    _fields(expected, {"file_sha256", "array_sha256"}, "selected plane lock")
    _need(type(payload) is bytes and 0 < len(payload) <= MAX_BYTES, "Use bounded NPY bytes.")
    _need(
        sparse._digest(expected["file_sha256"]) and _sha(payload) == expected["file_sha256"],
        "Selected plane file SHA-256 mismatch.",
    )
    stream = io.BytesIO(payload)
    try:
        version = np.lib.format.read_magic(stream)
        if version == (1, 0):
            header = np.lib.format.read_array_header_1_0(stream, max_header_size=2048)
        elif version == (2, 0):
            header = np.lib.format.read_array_header_2_0(stream, max_header_size=2048)
        else:
            raise RosterError("Use supported non-pickled numeric NPY bytes.")
    except (ValueError, OSError, EOFError) as exc:
        raise RosterError("Invalid non-pickled NPY header.") from exc
    array_shape, fortran, dtype = header
    _need(
        array_shape == tuple(shape) and not fortran
        and dtype.kind in "biuf" and 0 < dtype.itemsize <= 8
        and len(payload) - stream.tell() == shape[0] * shape[1] * dtype.itemsize,
        "Require exact contiguous numeric YX payload in the bound source frame.",
    )
    plane = np.frombuffer(payload, dtype=dtype, offset=stream.tell()).reshape(array_shape)
    _need(
        sparse._digest(expected["array_sha256"])
        and segmentation_array_sha256(plane) == expected["array_sha256"],
        "Selected plane array SHA-256 mismatch.",
    )
    return plane


def _settings(settings):
    _need(
        isinstance(settings, dict) and not set(settings) - (set(BASELINE_DEFAULTS) | {"threshold"})
        and settings.get("backend", "baseline") == "baseline",
        "This exporter accepts only the existing baseline structural segmentation settings.",
    )
    for key in ("gaussian_sigma_px", "closing_radius_px", "peak_min_distance_px"):
        if key in settings:
            _need(
                sparse._number(settings[key]) and 0 <= settings[key] <= 32,
                "Segmentation spatial settings exceed the bounded roster scope.",
            )


def _validate_request_metadata(request):
    """Validate the declaration without inspecting a supplied plane payload."""
    _fields(request, REQUEST_FIELDS, "observation request")
    _need(request["schema_version"] == REQUEST_SCHEMA, "Unsupported roster request schema.")
    _need(
        request["evidence_type"] in (FIXTURE, SOURCE_BOUND)
        and request["identity_channel"] == "488"
        and request["coordinate_space"] in ("native", "registered")
        and request["status"] in ("observed", "missing", "failed")
        and request["registration_qc"] in sparse.QC,
        "Invalid evidence, status, coordinate space or structural identity channel.",
    )
    _need(
        isinstance(request["well"], str)
        and re.fullmatch(r"[A-P](?:0[1-9]|1[0-9]|2[0-4])", request["well"]) is not None
        and sparse._identifier(request["site_or_scope"])
        and type(request["day"]) is int and request["day"] in sparse.DAYS,
        "Invalid well, physical site or scheduled visit.",
    )
    _settings(request["segmentation"])
    calibration = request["calibration"]
    _fields(calibration, {"status", "receipt_sha256"}, "calibration")
    _need(
        calibration["status"] in ("applied", "not_applied", "unknown")
        and (sparse._digest(calibration["receipt_sha256"]) if calibration["status"] == "applied"
             else calibration["receipt_sha256"] is None),
        "Invalid calibration disposition or receipt SHA-256.",
    )
    original, registered, transform = (request[name] for name in ("original", "registered", "transform"))
    observed = request["status"] == "observed"
    if request["evidence_type"] != FIXTURE or not observed:
        _need(request["fixture"] is None, "No built-in fixture is allowed for this evidence status.")
    if original is not None:
        _source(original, original=True)
    if not observed:
        _need(
            request["plane"] is None
            and registered is None and transform is None
            and (original is None and request["registration_qc"] == "missing"
                 if request["status"] == "missing" else request["registration_qc"] in ("fail", "unclear")),
            "Missing or failed observations cannot claim a measured plane or registered geometry.",
        )
        return None
    _need(original is not None, "An observed visit requires exact original acquisition identity.")
    if request["coordinate_space"] == "native":
        _need(registered is None and transform is None, "Native coordinates cannot carry registration.")
        _need(request["registration_qc"] in ("missing", "unclear"), "Native planes cannot pass registration.")
        shape = original["shape_yx"]
    else:
        _source(registered, original=False)
        try:
            sparse._affine(transform, original, registered)
        except ValueError as exc:
            raise RosterError("Transform does not bind exact original and registered frames.") from exc
        matrix = transform["matrix"]
        _need(
            matrix[0][:2] == [1, 0] and matrix[1][:2] == [0, 1]
            and original["frame_id"] != registered["frame_id"]
            and original["id"] != registered["id"]
            and original["shape_yx"] == registered["shape_yx"]
            and original["sha256"] != registered["sha256"]
            and registered["selector"] == "series=NA;scene=NA;position=NA;t=NA;z=NA;c=2"
            and request["registration_qc"] != "missing",
            "Require a distinct, already-registered, uncropped 488 field with an exact translation.",
        )
        shape = registered["shape_yx"]
    return shape


def _validate_request(request, plane_bytes):
    shape = _validate_request_metadata(request)
    if shape is None:
        _need(
            plane_bytes is None,
            "Missing or failed observations cannot claim a measured plane or registered geometry.",
        )
        return None
    if request["evidence_type"] == FIXTURE:
        _need(
            plane_bytes == fixture_plane_bytes(request["fixture"]),
            "Software fixtures must use the exact internally generated plane.",
        )
    return _checked_plane(plane_bytes, request["plane"], shape)


def build_observation(request, plane_bytes=None):
    """Return a draft and its labels; callers hold authorization for any real input.

    This pure function never opens a locator or creates production links, clearance,
    or an attestation. For fixture requests only the exact built-in plane is accepted.
    """
    try:
        payload = _encoded(request)
        request = json.loads(payload)
    except (ValueError, TypeError, OverflowError) as exc:
        raise RosterError("Require finite JSON-compatible observation declarations.") from exc
    plane = _validate_request(request, plane_bytes)
    scope = {key: request[key] for key in ("well", "site_or_scope", "day")}
    manifest = {
        "schema_version": ROSTER_SCHEMA,
        "normalized_request_sha256": _sha(payload),
        "observation": request,
        "population_status": request["status"].upper(),
        "population_scope": "ALL_DETECTOR_RETAINED_NUCLEI_NOT_VALIDATED_SOMA_OR_CELL_CENSUS",
        "identity_channel": "488",
        "coordinate_remap_applied": False,
        "independent_roster_attested": False,
        "scientific_accuracy": "NOT_EVALUATED",
        "segmentation": None,
        "detections": [],
        "registered_draft": None,
    }
    if plane is None:
        return manifest, None

    labels, metrics = segment_nuclei(plane, request["segmentation"])
    retained = detections_from_labels(labels)
    mask_sha = segmentation_array_sha256(labels)
    _need(
        metrics["mask_binding"]["image_array_sha256"] == request["plane"]["array_sha256"]
        and metrics["mask_binding"]["mask_array_sha256"] == mask_sha
        and metrics["nuclei_count"] == len(retained) == len({r.label for r in retained})
        and len(retained) + sum(metrics["removed_counts"].values()) == metrics["pre_filter_count"],
        "Detector receipt or full retained population is inconsistent.",
    )
    source = request["registered"] or request["original"]
    rows, projected = [], []
    for detection in retained:
        y, x = detection.centroid_yx
        # Coordinate values are measured in the supplied frame, never transformed again.
        uid = "nuc-" + _sha(_encoded([scope, source, mask_sha, detection.label]))
        qc = request["registration_qc"]
        flags = list(detection.flags)
        if qc == "pass" and flags:
            qc = "unclear"
        if request["registration_qc"] in ("fail", "unclear"):
            flags.append("registration_" + request["registration_qc"])
        rows.append({
            "detection_uid": uid, "source_id": source["id"], "frame_id": source["frame_id"],
            "label": detection.label, "centroid_yx": [y, x], "bbox_yxyx": list(detection.bbox_yxyx),
            "area_px": detection.area_px, "qc": qc, "flags": flags,
        })
        projected.append({
            "detection_id": uid, "neuron_candidate_id": uid,
            "source_id": source["id"], "frame_id": source["frame_id"],
            "x_px": x, "y_px": y, "channel": "488", "qc": qc, "flags": flags,
        })
    manifest["population_status"] = "OBSERVED" if rows else "OBSERVED_EMPTY"
    manifest["segmentation"] = {
        "backend": metrics["backend"],
        "settings": metrics["resolved_settings"],
        "threshold_value": metrics["threshold_value"],
        "pre_filter_count": metrics["pre_filter_count"],
        "retained_count": len(rows),
        "exclusion_counts": metrics["removed_counts"],
        "label_array_sha256": mask_sha,
        "labels_file_sha256": _sha(_npy(labels)),
    }
    manifest["detections"] = rows
    if request["coordinate_space"] == "registered":
        manifest["registered_draft"] = {
            **scope,
            "registered_source_id": source["id"],
            "registered_frame_id": source["frame_id"],
            "registered_sha256": source["sha256"],
            "complete": False,
            "receipt_ref": None,
            "detections": projected,
        }
    return manifest, labels


def export_fixture(request_path, expected_request_sha256, out):
    """The CLI can execute the named built-in fixture only, never caller pixels."""
    from ..researcher import _check_output

    _need(sparse._digest(expected_request_sha256), "An independently supplied request SHA-256 is required.")
    path, _, request = bridge._json_bytes(
        request_path, expected=expected_request_sha256, cap=64 * 1024
    )
    _need(
        isinstance(request, dict) and request.get("evidence_type") == FIXTURE,
        "Roster CLI is generated-fixture-only; authentic pixel ingress is not available.",
    )
    output = _check_output(out, (path,))
    plane = fixture_plane_bytes(request.get("fixture")) if request.get("status") == "observed" else None
    report, labels = build_observation(request, plane)
    report["request_sha256"] = expected_request_sha256
    dossier = _encoded(report) + b"\n"
    output.mkdir(parents=False, mode=0o700)
    if labels is not None:
        bridge._write(output, "labels.npy", _npy(labels))
    bridge._write(output, "nuclear_roster.json", dossier)
    return report
