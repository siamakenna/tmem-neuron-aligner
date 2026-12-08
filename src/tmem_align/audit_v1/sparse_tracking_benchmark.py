"""Read-only, 488-only sparse-visit association receipts and geometry benchmark.

Image hashes here are declarations in a receipt, never fresh image authentication.
The existing production template tracker is not invoked or replaced.
"""

import copy
import csv
import hashlib
import json
import math
import os
import platform
import re
import statistics
import subprocess
import sys
import time
from collections import Counter
from itertools import pairwise
from pathlib import Path

from ..source_context import frozen_source_bytes, source_root
from .full_plate import REPO, plain, private_output, write_json

DAYS = (8, 12, 16, 20, 25, 29, 32, 36, 39)
SCHEMA = "tmem.sparse_tracking_input.v1"
CAP_BYTES = 16 * 1024 * 1024
MAX_GROUPS = 20
MAX_PER_FRAME = 500
MAX_DETECTIONS = 5000
QC = ("pass", "fail", "unclear", "missing")
IDENTITY = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
BASELINE_STATUSES = ("PROPOSED", "NO_CANDIDATE", "ABSTAINED", "QC_BLOCKED", "MISSING")
FORBIDDEN = ("561", "mcherry", "reporter", "phenotype", "puncta", "diffuse", "intensity")
CANDIDATE_FIELDS = (
    "well",
    "site_or_scope",
    "case_id",
    "difficulty",
    "from_day",
    "to_day",
    "from_detection",
    "from_neuron_candidate",
    "proposed_to_detection",
    "nearest_to_detection",
    "distance_px",
    "runner_up_gap_px",
    "destination_ambiguous",
    "many_to_one_competition",
    "status",
    "reason",
    "coordinate_frame",
    "units",
    "from_original_source_id",
    "from_registered_source_id",
    "from_original_source_sha256",
    "from_registered_source_sha256",
    "source_detection_qc",
    "source_flags",
    "source_registration_flags",
    "source_score",
    "source_score_kind",
    "source_roi",
    "source_transform",
    "destination_original_source_id",
    "destination_original_source_sha256",
    "destination_registered_source_id",
    "destination_registered_source_sha256",
    "destination_transform",
    "destination_registration_flags",
    "baseline_method",
    "baseline_status",
    "baseline_to_detection",
    "baseline_score",
    "baseline_flags",
    "baseline_distance_px",
    "agreement",
    "comparison_reason",
)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _need(condition, reason):
    if not condition:
        raise ValueError(reason)


def _identifier(value):
    return isinstance(value, str) and bool(value) and value == value.strip() and "\x00" not in value


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _shape(value):
    return (
        isinstance(value, list)
        and len(value) == 2
        and all(type(n) is int and 0 < n <= 1000000 for n in value)
    )


def _object(value, required, optional=(), *, where="record"):
    _need(isinstance(value, dict), "Invalid object: " + where)
    _need(
        set(required).issubset(value) and not set(value) - set(required) - set(optional),
        "Missing/unsupported fields: " + where,
    )


def _flags(value):
    return isinstance(value, list) and all(_identifier(v) for v in value)


def _no_reporter(value):
    if isinstance(value, dict):
        for key, item in value.items():
            _need(
                isinstance(key, str) and not any(w in key.lower() for w in FORBIDDEN),
                "Reporter-derived/unsupported feature field forbidden",
            )
            _no_reporter(item)
    elif isinstance(value, list):
        for item in value:
            _no_reporter(item)
    elif isinstance(value, float):
        _need(math.isfinite(value), "Nonfinite metadata")
    elif isinstance(value, str):
        _need(not re.search(r"[\ud800-\udfff]", value), "Invalid Unicode scalar in receipt")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        _need(key not in result, "Duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("Nonfinite JSON constant")


def _read(path):
    path = plain(path)
    _need(
        path.suffix == ".json" and path.is_file() and path.stat().st_size <= CAP_BYTES,
        "Require bounded, existing .json metadata file",
    )
    with path.open("rb") as stream:
        data = stream.read(CAP_BYTES + 1)
    _need(len(data) <= CAP_BYTES, "Metadata file exceeds cap")
    document = json.loads(
        data.decode("utf-8-sig"), object_pairs_hook=_unique_object, parse_constant=_invalid_constant
    )
    return document, _sha(data)


def _source_key(source):
    return source["id"], source["frame_id"]


def _group_key(group):
    return group["well"], group["site_or_scope"]


def _affine(transform, original, registered):
    fields = (
        "schema_version",
        "source_frame",
        "destination_frame",
        "source_image_ids",
        "destination_image_ids",
        "source_shape_yx",
        "destination_shape_yx",
        "convention",
        "units",
        "matrix",
        "evidence",
        "assurance",
    )
    _object(transform, fields, where="transform")
    _need(
        transform["schema_version"] == "tmem.spatial_transform.v1"
        and transform["convention"] == "COLUMN_HOMOGENEOUS_XY"
        and transform["units"] == "pixels",
        "Invalid transform convention",
    )
    _need(
        _identifier(transform["evidence"]) and _identifier(transform["assurance"]),
        "Missing recorded transform evidence/assurance",
    )
    for prefix, source in (("source", original), ("destination", registered)):
        _need(
            transform[prefix + "_frame"] == source["frame_id"]
            and transform[prefix + "_image_ids"] == [source["id"]]
            and _shape(transform[prefix + "_shape_yx"])
            and transform[prefix + "_shape_yx"] == source["shape_yx"],
            "Transform endpoint/frame/shape mismatch",
        )
    matrix = transform["matrix"]
    _need(
        isinstance(matrix, list)
        and len(matrix) == 3
        and all(
            isinstance(row, list) and len(row) == 3 and all(_number(v) for v in row)
            for row in matrix
        ),
        "Invalid affine matrix",
    )
    _need(matrix[2] == [0, 0, 1], "Perspective affine forbidden")
    a, b, tx = map(float, matrix[0])
    c, d, ty = map(float, matrix[1])
    det = a * d - b * c
    _need(math.isfinite(det) and abs(det) >= 1e-12, "Singular affine")
    _need(
        original["frame_id"] != registered["frame_id"] or matrix == IDENTITY,
        "Nonidentity transform of the same exact frame",
    )
    height, width = original["shape_yx"]
    _need(
        all(
            math.isfinite(a * x + b * y + tx) and math.isfinite(c * x + d * y + ty)
            for x in (0, width - 1)
            for y in (0, height - 1)
        ),
        "Nonfinite affine projection at a source image corner",
    )


def _detection(d, frame, group, sources, roi_bindings):
    required = (
        "detection_id",
        "neuron_candidate_id",
        "source_id",
        "frame_id",
        "x_px",
        "y_px",
        "channel",
        "qc",
        "flags",
    )
    _object(d, required, ("score", "score_kind", "roi"), where="detection")
    _need(
        all(_identifier(d[k]) for k in ("detection_id", "neuron_candidate_id")),
        "Invalid detection ID",
    )
    _need(
        d["source_id"] == frame["registered_source_id"]
        and d["frame_id"] == group["coordinate_frame"]
        and d["channel"] == "488",
        "Detection source/frame/channel mismatch",
    )
    _need(d["qc"] in QC and _flags(d["flags"]), "Invalid detection QC")
    y, x = d["y_px"], d["x_px"]
    _need(
        _number(y)
        and _number(x)
        and 0 <= y < group["shape_yx"][0]
        and 0 <= x < group["shape_yx"][1],
        "Detection outside image bounds",
    )
    _need(("score" in d) == ("score_kind" in d), "Score requires an explicit score kind")
    if "score" in d:
        _need(_number(d["score"]) and _identifier(d["score_kind"]), "Invalid structural score")
        _need(
            not any(term in d["score_kind"].lower() for term in FORBIDDEN if term != "intensity"),
            "Reporter-derived score kind forbidden",
        )
    if "roi" in d:
        roi = d["roi"]
        _object(
            roi,
            (
                "id",
                "owner_neuron_candidate_id",
                "source_id",
                "frame_id",
                "geometry_channel",
                "sha256",
            ),
            where="ROI",
        )
        _need(_identifier(roi["id"]) and _digest(roi["sha256"]), "Invalid ROI ID/hash")
        _need(
            roi["owner_neuron_candidate_id"] == d["neuron_candidate_id"]
            and roi["source_id"] == d["source_id"]
            and roi["frame_id"] == d["frame_id"]
            and roi["geometry_channel"] == "488",
            "ROI source/frame/ownership/channel mismatch",
        )
        binding = (
            roi["owner_neuron_candidate_id"],
            roi["sha256"],
            roi["frame_id"],
            group["shape_yx"],
            _group_key(group),
        )
        previous = roi_bindings.setdefault(roi["id"], binding)
        _need(previous == binding, "Contradictory reused ROI ownership/content")
    _need((d["source_id"], d["frame_id"]) in sources, "Unknown detection source")


def _population(document):
    return {
        "evidence_type": document["evidence_type"],
        "sources": document["sources"],
        "groups": document["groups"],
    }


def population_digest(document):
    """Canonical normalized detection population, excluding optional recorded links."""
    normalized = validate_bundle(document, validate_baseline=False)
    return _sha(_canonical(_population(normalized)))


def _baseline(baseline, document, lookup):
    _object(
        baseline,
        ("method", "implementation_sha256", "config_sha256", "population_sha256", "links"),
        ("provenance_id",),
        where="baseline",
    )
    _need(
        baseline["method"] in ("RECORDED_PRODUCTION", "FIXTURE_CONTROL_NOT_PRODUCTION"),
        "Invalid recorded baseline identity",
    )
    _need(
        all(
            _digest(baseline[k])
            for k in ("implementation_sha256", "config_sha256", "population_sha256")
        ),
        "Invalid recorded baseline digest",
    )
    _need(
        not (
            document["evidence_type"] == "SOFTWARE_FIXTURE_ONLY"
            and baseline["method"] == "RECORDED_PRODUCTION"
        ),
        "Fixture cannot supply production links",
    )
    _need(
        "provenance_id" not in baseline or _identifier(baseline["provenance_id"]),
        "Invalid baseline provenance identifier",
    )
    _need(
        baseline["population_sha256"] == _sha(_canonical(_population(document))),
        "Recorded baseline population mismatch",
    )
    links = baseline["links"]
    _need(
        isinstance(links, list) and len(links) <= MAX_DETECTIONS, "Invalid/bounded baseline links"
    )
    seen = set()
    for link in links:
        _object(
            link,
            (
                "well",
                "site_or_scope",
                "from_day",
                "from_detection",
                "to_day",
                "status",
                "to_detection",
                "score",
                "flags",
            ),
            where="baseline link",
        )
        day, next_day = link["from_day"], link["to_day"]
        _need(
            type(day) is int
            and day in DAYS[:-1]
            and type(next_day) is int
            and next_day == DAYS[DAYS.index(day) + 1],
            "Nonadjacent recorded baseline visits",
        )
        _need(
            _identifier(link["well"])
            and _identifier(link["site_or_scope"])
            and _identifier(link["from_detection"]),
            "Invalid recorded link key",
        )
        group = link["well"], link["site_or_scope"]
        start = (*group, day, link["from_detection"])
        _need(start in lookup and start not in seen, "Duplicate/unknown recorded baseline anchor")
        seen.add(start)
        _need(
            link["status"] in BASELINE_STATUSES and _flags(link["flags"]), "Invalid baseline status"
        )
        _need(link["score"] is None or _number(link["score"]), "Invalid recorded baseline score")
        if link["status"] == "PROPOSED":
            _need(
                _identifier(link["to_detection"])
                and (*group, next_day, link["to_detection"]) in lookup,
                "Unknown recorded baseline destination",
            )
        else:
            _need(link["to_detection"] is None, "Nonproposal baseline has a destination")
    links.sort(key=lambda x: (x["well"], x["site_or_scope"], x["from_day"], x["from_detection"]))


def validate_bundle(document, *, validate_baseline=True):
    """Validate every direct entry point; no image, video, or referenced path is opened."""
    _object(
        document,
        ("schema_version", "evidence_type", "provenance", "selection", "sources", "groups"),
        ("baseline",),
        where="bundle",
    )
    _no_reporter(document)
    _need(document["schema_version"] == SCHEMA, "Unsupported adapter schema")
    _need(
        document["evidence_type"] in ("SOFTWARE_FIXTURE_ONLY", "AUTHENTIC_SOURCE_METADATA"),
        "Unsupported evidence type",
    )
    _object(
        document["provenance"],
        ("run_id", "config_id", "config_sha256", "version", "receipt_id"),
        where="provenance",
    )
    _need(
        all(
            _identifier(document["provenance"][k])
            for k in ("run_id", "config_id", "version", "receipt_id")
        )
        and _digest(document["provenance"]["config_sha256"]),
        "Invalid configuration provenance",
    )
    _object(document["selection"], ("case_ids", "limits"), where="selection")
    cases = document["selection"]["case_ids"]
    _need(
        isinstance(cases, list)
        and all(_identifier(c) for c in cases)
        and len(cases) == len(set(cases))
        and _identifier(document["selection"]["limits"]),
        "Invalid frozen selection",
    )
    records, groups = document["sources"], document["groups"]
    _need(isinstance(records, list) and len(records) <= 2 * MAX_GROUPS * len(DAYS), "Source cap")
    _need(isinstance(groups, list) and 0 < len(groups) <= MAX_GROUPS, "Group cap")
    sources, digests, containers = {}, {}, {}
    for source in records:
        _object(
            source,
            ("id", "sha256", "channel", "frame_id", "shape_yx"),
            ("path", "selector", "receipt_id", "container_id"),
            where="source",
        )
        _need(
            all(_identifier(source[k]) for k in ("id", "frame_id"))
            and _digest(source["sha256"])
            and source["channel"] == "488"
            and _shape(source["shape_yx"]),
            "Invalid source/frame/channel/hash",
        )
        _need(
            all(
                _identifier(source[k])
                for k in ("path", "selector", "receipt_id", "container_id")
                if k in source
            ),
            "Invalid source context",
        )
        key = _source_key(source)
        _need(key not in sources, "Duplicate source/frame")
        sources[key] = source
        previous = digests.setdefault(source["id"], source["sha256"])
        _need(previous == source["sha256"], "Contradictory source ID digest")
        if "container_id" in source:
            _need("selector" in source, "Container-backed source requires an indexed selector")
            prior = containers.setdefault(source["container_id"], source["sha256"])
            _need(prior == source["sha256"], "Contradictory container ID digest")
    group_ids, frame_ids, frames_in_scope, roi_bindings, lookup = set(), set(), {}, {}, {}
    indexed_in_scope = {}
    seen_cases, count = set(), 0
    for group in groups:
        _object(
            group,
            (
                "well",
                "site_or_scope",
                "site_kind",
                "case_id",
                "difficulty",
                "coordinate_frame",
                "units",
                "shape_yx",
                "frames",
            ),
            where="group",
        )
        _need(
            _identifier(group["well"])
            and re.fullmatch(r"[A-P](0[1-9]|1[0-9]|2[0-4])", group["well"])
            and all(
                _identifier(group[k])
                for k in ("site_or_scope", "case_id", "difficulty", "coordinate_frame")
            ),
            "Invalid group identity",
        )
        _need(
            group["site_kind"] in ("physical-site", "stored-selector", "fixture")
            and group["units"] == "pixels"
            and _shape(group["shape_yx"]),
            "Invalid group frame/units",
        )
        _need(
            group["coordinate_frame"] not in ("registered_488", "REGISTERED_COMMON_OVERLAP"),
            "Generic coordinate frame is insufficient",
        )
        _need(
            document["evidence_type"] != "SOFTWARE_FIXTURE_ONLY" or group["site_kind"] == "fixture",
            "Fixture cannot declare a physical site",
        )
        _need(
            document["evidence_type"] != "AUTHENTIC_SOURCE_METADATA"
            or group["site_kind"] != "fixture",
            "Authentic metadata cannot claim a fixture site",
        )
        key = _group_key(group)
        _need(key not in group_ids, "Duplicate group")
        group_ids.add(key)
        _need(group["coordinate_frame"] not in frame_ids, "Registered frame reused across groups")
        frame_ids.add(group["coordinate_frame"])
        seen_cases.add(group["case_id"])
        frames = group["frames"]
        _need(isinstance(frames, list) and len(frames) <= len(DAYS), "Frame cap")
        seen_days = set()
        for frame in frames:
            _object(
                frame,
                ("day", "time_index", "status", "registration_qc", "flags", "detections"),
                (
                    "original_source_id",
                    "original_frame_id",
                    "registered_source_id",
                    "registered_frame_id",
                    "transform",
                ),
                where="frame",
            )
            day = frame["day"]
            _need(
                type(day) is int
                and day in DAYS
                and day not in seen_days
                and type(frame["time_index"]) is int
                and frame["time_index"] == DAYS.index(day),
                "Invalid/duplicate visit ordering or index",
            )
            seen_days.add(day)
            _need(
                frame["status"] in ("observed", "missing")
                and frame["registration_qc"] in QC
                and _flags(frame["flags"]),
                "Invalid frame disposition/QC",
            )
            detections = frame["detections"]
            _need(
                isinstance(detections, list) and len(detections) <= MAX_PER_FRAME,
                "Detection frame cap",
            )
            count += len(detections)
            _need(count <= MAX_DETECTIONS, "Total detection cap")
            if frame["status"] == "missing":
                _need(
                    not detections
                    and not set(frame)
                    & {
                        "original_source_id",
                        "original_frame_id",
                        "registered_source_id",
                        "registered_frame_id",
                        "transform",
                    },
                    "Missing frame cannot invent detections/sources/transforms",
                )
                continue
            _need(
                all(
                    _identifier(frame.get(k))
                    for k in (
                        "original_source_id",
                        "original_frame_id",
                        "registered_source_id",
                        "registered_frame_id",
                    )
                )
                and "transform" in frame,
                "Observed frame missing lineage",
            )
            original_key = frame["original_source_id"], frame["original_frame_id"]
            registered_key = frame["registered_source_id"], frame["registered_frame_id"]
            _need(original_key in sources and registered_key in sources, "Unknown frame source")
            original, registered = sources[original_key], sources[registered_key]
            _need(
                registered["frame_id"] == group["coordinate_frame"]
                and registered["shape_yx"] == group["shape_yx"],
                "Mixed registered coordinate frames or shapes",
            )
            for source_key in (original_key, registered_key):
                previous = frames_in_scope.setdefault(source_key, (key, day))
                _need(previous == (key, day), "Source/frame reused across different group or day")
                source = sources[source_key]
                if "container_id" in source:
                    observation = (source["container_id"], source["sha256"], source["selector"])
                    previous = indexed_in_scope.setdefault(observation, (key, day))
                    _need(
                        previous == (key, day),
                        "Indexed observation reused across different group or day",
                    )
            _affine(frame["transform"], original, registered)
            detection_ids, owners = set(), set()
            for detection in detections:
                _detection(detection, frame, group, sources, roi_bindings)
                _need(
                    detection["detection_id"] not in detection_ids
                    and detection["neuron_candidate_id"] not in owners,
                    "Ambiguous duplicate detection/candidate",
                )
                detection_ids.add(detection["detection_id"])
                owners.add(detection["neuron_candidate_id"])
                lookup[(*key, day, detection["detection_id"])] = detection
    _need(seen_cases == set(cases), "Frozen case selection mismatch")
    result = copy.deepcopy(document)
    result["selection"]["case_ids"] = sorted(cases)
    result["sources"].sort(key=_source_key)
    result["groups"].sort(key=_group_key)
    for group in result["groups"]:
        group["frames"].sort(key=lambda f: f["day"])
        for frame in group["frames"]:
            frame["detections"].sort(key=lambda d: d["detection_id"])
    if "baseline" in result and validate_baseline:
        _baseline(result["baseline"], result, lookup)
    return result


def load_bundle(path, *, expected_sha256=None):
    document, digest = _read(path)
    _need(expected_sha256 is None or _digest(expected_sha256), "Invalid locked input SHA-256")
    _need(expected_sha256 is None or digest == expected_sha256, "Input SHA-256 mismatch")
    return validate_bundle(document)


def _distance(a, b):
    return math.hypot(a["x_px"] - b["x_px"], a["y_px"] - b["y_px"])


def _distribution(values):
    if not values:
        return {"count": 0, "min": None, "median": None, "mean": None, "max": None}
    return {
        "count": len(values),
        "min": min(values),
        "median": statistics.median(values),
        "mean": statistics.mean(values),
        "max": max(values),
    }


def baseline_snapshot():
    """Current bytes/config only, explicitly not a fresh execution of production."""
    files = (
        "scripts/make_soma_anchored_bbox_movies_v2.py",
        "src/tmem_align/register.py",
        "configs/unified_tmem_frozen.json",
    )
    hashes = {}
    config = None
    for relative in files:
        data = frozen_source_bytes(relative)
        hashes[relative] = _sha(data)
        if relative.endswith(".json"):
            config = json.loads(
                data, object_pairs_hook=_unique_object, parse_constant=_invalid_constant
            )
    _need(
        isinstance(config, dict) and config.get("status") == "FROZEN_BASELINE",
        "Invalid frozen baseline configuration",
    )
    try:
        tracking = config["frozen_tmem"]["stage_config"]["tracking"]
        config_id, version, provenance = (
            config[k] for k in ("config_id", "source_version", "provenance")
        )
    except (KeyError, TypeError):
        raise ValueError("Missing frozen baseline tracking provenance") from None
    try:
        head = subprocess.run(
            ["git", "-C", str(source_root()), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        head = None
    return {
        "method": "PRODUCTION_488_TEMPLATE_MATCH_SOURCE_SNAPSHOT_ONLY",
        "executed_here": False,
        "association_results_available": False,
        "checkout_head": head,
        "file_sha256": hashes,
        "configuration_context": tracking,
        "configuration_context_limit": "Frozen diagnostic projection context, not proof of historical tracker invocation arguments",
        "config_id": config_id,
        "config_source_version": version,
        "config_provenance": provenance,
    }


def _matches_snapshot(declared, snapshot):
    hashes = snapshot["file_sha256"]
    return (
        declared["implementation_sha256"] == hashes["scripts/make_soma_anchored_bbox_movies_v2.py"]
        and declared["config_sha256"] == hashes["configs/unified_tmem_frozen.json"]
    )


def compare(bundle, *, max_distance_px=60.0, ambiguity_margin_px=10.0):
    document = validate_bundle(bundle)
    declared = document.get("baseline")
    if declared and declared["method"] == "RECORDED_PRODUCTION":
        _need(
            _matches_snapshot(declared, baseline_snapshot()),
            "Recorded production code/config does not match current frozen baseline",
        )
    return _compare(document, max_distance_px, ambiguity_margin_px)


def _compare(document, max_distance_px, ambiguity_margin_px):
    _need(
        _number(max_distance_px)
        and 0 < max_distance_px <= 1000000
        and _number(ambiguity_margin_px)
        and 0 <= ambiguity_margin_px <= 1000000,
        "Invalid bounded distance gate or ambiguity margin",
    )
    baseline = document.get("baseline")
    baseline_rows = (
        {
            (r["well"], r["site_or_scope"], r["from_day"], r["from_detection"]): r
            for r in baseline["links"]
        }
        if baseline
        else {}
    )
    sources = {_source_key(s): s for s in document["sources"]}
    links, pairs = [], []
    baseline_targets = Counter()
    for group in document["groups"]:
        group_key = _group_key(group)
        frames = {f["day"]: f for f in group["frames"]}
        for day, next_day in pairwise(DAYS):
            previous, future = frames.get(day), frames.get(next_day)
            left = previous["detections"] if previous else []
            right = future["detections"] if future else []
            reason = None
            if not previous or not future:
                reason = (
                    "UNRECORDED_SOURCE_VISIT" if not previous else "UNRECORDED_DESTINATION_VISIT"
                )
            elif previous["status"] == "missing" or future["status"] == "missing":
                reason = (
                    "MISSING_SOURCE_VISIT"
                    if previous["status"] == "missing"
                    else "MISSING_DESTINATION_VISIT"
                )
            elif previous["registration_qc"] != "pass" or future["registration_qc"] != "pass":
                reason = "REGISTRATION_QC_BLOCKED"
            eligible_left = [d for d in left if d["qc"] == "pass"]
            eligible_right = [d for d in right if d["qc"] == "pass"]
            pair = {
                "well": group["well"],
                "site_or_scope": group["site_or_scope"],
                "case_id": group["case_id"],
                "difficulty": group["difficulty"],
                "from_day": day,
                "to_day": next_day,
                "elapsed_days": next_day - day,
                "source_visit_status": previous["status"] if previous else "unrecorded",
                "destination_visit_status": future["status"] if future else "unrecorded",
                "source_registration_qc": previous["registration_qc"] if previous else "unrecorded",
                "destination_registration_qc": future["registration_qc"]
                if future
                else "unrecorded",
                "source_detections": len(left),
                "destination_detections": len(right),
                "eligible_source_detections": len(eligible_left) if reason is None else 0,
                "eligible_destination_detections": len(eligible_right) if reason is None else 0,
                "pair_eligible": reason is None,
                "reason": reason or "OBSERVED_REGISTERED_PAIR",
                "possible_collision_targets": 0,
                "post_abstention_collision_targets": 0,
            }
            nearest_targets = Counter()
            proposed_targets = Counter()
            pair_links = []
            right_by_id = {d["detection_id"]: d for d in right}
            destination = (
                sources[(future["registered_source_id"], future["registered_frame_id"])]
                if future and future["status"] == "observed"
                else None
            )
            dest_original = (
                sources[(future["original_source_id"], future["original_frame_id"])]
                if destination
                else None
            )
            for detection in left:
                row = {
                    "well": group["well"],
                    "site_or_scope": group["site_or_scope"],
                    "case_id": group["case_id"],
                    "difficulty": group["difficulty"],
                    "from_day": day,
                    "to_day": next_day,
                    "from_detection": detection["detection_id"],
                    "from_neuron_candidate": detection["neuron_candidate_id"],
                    "proposed_to_detection": None,
                    "nearest_to_detection": None,
                    "distance_px": None,
                    "runner_up_gap_px": None,
                    "destination_ambiguous": False,
                    "many_to_one_competition": False,
                    "status": "BLOCKED",
                    "reason": reason,
                    "coordinate_frame": group["coordinate_frame"],
                    "units": "pixels",
                    "from_original_source_id": previous["original_source_id"],
                    "from_registered_source_id": previous["registered_source_id"],
                    "from_original_source_sha256": sources[
                        (previous["original_source_id"], previous["original_frame_id"])
                    ]["sha256"],
                    "from_registered_source_sha256": sources[
                        (previous["registered_source_id"], previous["registered_frame_id"])
                    ]["sha256"],
                    "source_detection_qc": detection["qc"],
                    "source_flags": detection["flags"],
                    "source_registration_flags": previous["flags"],
                    "source_score": detection.get("score"),
                    "source_score_kind": detection.get("score_kind"),
                    "source_roi": detection.get("roi"),
                    "source_transform": previous["transform"],
                    "destination_original_source_id": dest_original["id"]
                    if dest_original
                    else None,
                    "destination_original_source_sha256": dest_original["sha256"]
                    if dest_original
                    else None,
                    "destination_registered_source_id": destination["id"] if destination else None,
                    "destination_registered_source_sha256": destination["sha256"]
                    if destination
                    else None,
                    "destination_transform": future["transform"] if destination else None,
                    "destination_registration_flags": future["flags"] if future else [],
                    "baseline_method": baseline["method"] if baseline else "UNAVAILABLE",
                    "baseline_status": "UNAVAILABLE",
                    "baseline_to_detection": None,
                    "baseline_score": None,
                    "baseline_flags": [],
                    "baseline_distance_px": None,
                    "agreement": None,
                    "comparison_reason": "NO_EXACT_RECORDED_BASELINE",
                }
                if reason is None and detection["qc"] != "pass":
                    row["reason"] = "SOURCE_DETECTION_QC_BLOCKED"
                elif reason is None and right and not eligible_right:
                    row["reason"] = "DESTINATION_DETECTION_QC_BLOCKED"
                elif reason is None:
                    ranked = sorted(
                        ((_distance(detection, d), d) for d in eligible_right),
                        key=lambda v: (v[0], v[1]["detection_id"]),
                    )
                    valid = [v for v in ranked if v[0] <= max_distance_px]
                    row["status"], row["reason"] = (
                        "NO_CANDIDATE",
                        "NO_ELIGIBLE_DESTINATION_WITHIN_GATE",
                    )
                    if valid:
                        distance, target = valid[0]
                        row["nearest_to_detection"] = target["detection_id"]
                        row["distance_px"] = distance
                        nearest_targets[target["detection_id"]] += 1
                        if len(valid) > 1:
                            row["runner_up_gap_px"] = valid[1][0] - distance
                            row["destination_ambiguous"] = (
                                row["runner_up_gap_px"] <= ambiguity_margin_px
                            )
                        reverse_limit = min(max_distance_px, distance + ambiguity_margin_px)
                        row["many_to_one_competition"] = any(
                            other["detection_id"] != detection["detection_id"]
                            and _distance(other, target) <= reverse_limit
                            for other in eligible_left
                        )
                        if row["many_to_one_competition"]:
                            row["status"], row["reason"] = "ABSTAINED", "MANY_TO_ONE_COMPETITION"
                        elif row["destination_ambiguous"]:
                            row["status"], row["reason"] = "ABSTAINED", "AMBIGUOUS_DESTINATION"
                        else:
                            row["status"], row["reason"] = "PROPOSED", "GEOMETRY_ONLY_NOT_IDENTITY"
                            row["proposed_to_detection"] = target["detection_id"]
                            proposed_targets[target["detection_id"]] += 1
                recorded = baseline_rows.get((*group_key, day, detection["detection_id"]))
                if recorded:
                    row.update(
                        baseline_status=recorded["status"],
                        baseline_to_detection=recorded["to_detection"],
                        baseline_score=recorded["score"],
                        baseline_flags=recorded["flags"],
                        comparison_reason="NONCOMPARABLE_STATUS_OR_QC",
                    )
                    target = None
                    if recorded["status"] == "PROPOSED":
                        target = right_by_id[recorded["to_detection"]]
                        row["baseline_distance_px"] = _distance(detection, target)
                        baseline_targets[(*group_key, next_day, recorded["to_detection"])] += 1
                    comparable = {"PROPOSED", "NO_CANDIDATE"}
                    if (
                        row["status"] in comparable
                        and recorded["status"] in comparable
                        and (target is None or target["qc"] == "pass")
                    ):
                        row["agreement"] = (
                            row["status"] == recorded["status"]
                            and row["proposed_to_detection"] == recorded["to_detection"]
                        )
                        row["comparison_reason"] = "RECORDED_LINK_AGREEMENT_NOT_ACCURACY"
                pair_links.append(row)
            pair["possible_collision_targets"] = sum(v > 1 for v in nearest_targets.values())
            pair["post_abstention_collision_targets"] = sum(
                v > 1 for v in proposed_targets.values()
            )
            links.extend(pair_links)
            pairs.append(pair)
    statuses = Counter(row["status"] for row in links)
    comparisons = [r["agreement"] for r in links if r["agreement"] is not None]
    groups_summary = []
    for group in document["groups"]:
        key = _group_key(group)
        subset = [r for r in links if (r["well"], r["site_or_scope"]) == key]
        frames = group["frames"]
        groups_summary.append(
            {
                "well": key[0],
                "site_or_scope": key[1],
                "case_id": group["case_id"],
                "difficulty": group["difficulty"],
                "recorded_days": [f["day"] for f in frames],
                "missing_days": [f["day"] for f in frames if f["status"] == "missing"],
                "unrecorded_days": [d for d in DAYS if d not in {f["day"] for f in frames}],
                "observed_zero_detection_days": [
                    f["day"] for f in frames if f["status"] == "observed" and not f["detections"]
                ],
                "link_status_counts": dict(sorted(Counter(r["status"] for r in subset).items())),
                "distances_px": _distribution(
                    [r["distance_px"] for r in subset if r["distance_px"] is not None]
                ),
            }
        )
    return {
        "schema_version": "tmem.sparse_tracking_comparison.v1",
        "evidence_type": document["evidence_type"],
        "population_sha256": _sha(_canonical(_population(document))),
        "expected_days": list(DAYS),
        "options": {
            "max_distance_px": max_distance_px,
            "ambiguity_margin_px": ambiguity_margin_px,
            "channel": "488",
            "bridge_missing_visits": False,
            "use_scores": False,
        },
        "source_assurance": "RECEIPT_DECLARED_IMAGE_HASHES_NOT_FRESH_IMAGE_AUTHENTICATION",
        "scientific_inference_ready": False,
        "accepted_ids": [],
        "adopted": False,
        "precision": None,
        "recall": None,
        "false_match_rate": None,
        "segmentation_accuracy": None,
        "tracking_accuracy": None,
        "baseline_availability": baseline["method"] if baseline else "UNAVAILABLE",
        "baseline_declaration": baseline,
        "provenance": document["provenance"],
        "selection": document["selection"],
        "sources": document["sources"],
        "input_groups": document["groups"],
        "groups": groups_summary,
        "pair_coverage": pairs,
        "links": links,
        "counts": {
            "groups": len(document["groups"]),
            "detections": sum(
                len(f["detections"]) for g in document["groups"] for f in g["frames"]
            ),
            "scheduled_pairs": len(pairs),
            "eligible_visit_pairs": sum(p["pair_eligible"] for p in pairs),
            "candidate_links": len(links),
            "status": {
                s: statuses[s] for s in ("PROPOSED", "ABSTAINED", "NO_CANDIDATE", "BLOCKED")
            },
            "possible_collision_targets": sum(p["possible_collision_targets"] for p in pairs),
            "post_abstention_collision_targets": sum(
                p["post_abstention_collision_targets"] for p in pairs
            ),
            "ambiguous_destination_rows": sum(r["destination_ambiguous"] for r in links),
            "many_to_one_competition_rows": sum(r["many_to_one_competition"] for r in links),
            "blocked_reasons": dict(
                sorted(Counter(r["reason"] for r in links if r["status"] == "BLOCKED").items())
            ),
            "baseline_many_to_one_targets": sum(n > 1 for n in baseline_targets.values()),
            "agreement_denominator": len(comparisons),
            "agreements": sum(comparisons) if comparisons else None,
            "disagreements": len(comparisons) - sum(comparisons) if comparisons else None,
        },
        "distance_distribution_px": _distribution(
            [r["distance_px"] for r in links if r["distance_px"] is not None]
        ),
        "registration_qc_distribution": dict(
            sorted(
                Counter(
                    f["registration_qc"] for g in document["groups"] for f in g["frames"]
                ).items()
            )
        ),
        "limits": [
            "Geometry and declared linkage are not independent same-cell identity or ROI ownership.",
            "No reference labels or biological accuracy protocol supplied.",
            "Missing reviews are not negatives; QC failures are not cell death.",
            "Source coordinates are already registered; no transform reapplied.",
            "Frozen production source/config context is not a new production tracking execution.",
        ],
    }


def _csv_value(value):
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        value = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _csv(path, rows, fields):
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows({k: _csv_value(row.get(k)) for k in fields} for row in rows)
    path.chmod(0o600)


def _text(path, text):
    with path.open("x", encoding="utf-8") as stream:
        stream.write(text)
    path.chmod(0o600)


def run(input_path, out, *, expected_sha256=None, max_distance_px=60.0, ambiguity_margin_px=10.0):
    started = time.perf_counter()
    raw, input_hash = _read(input_path)
    _need(expected_sha256 is None or _digest(expected_sha256), "Invalid locked input SHA-256")
    _need(expected_sha256 is None or input_hash == expected_sha256, "Input SHA-256 mismatch")
    document = validate_bundle(raw)
    snapshot = baseline_snapshot()
    declared = document.get("baseline")
    production = declared is not None and declared["method"] == "RECORDED_PRODUCTION"
    if production:
        _need(
            _matches_snapshot(declared, snapshot),
            "Recorded production code/config does not match current frozen baseline",
        )
    report = _compare(document, max_distance_px, ambiguity_margin_px)
    report.update(input_sha256=input_hash, baseline_source_snapshot=snapshot)
    report["recorded_production_matches_current_source_snapshot"] = True if production else None
    report["comparator_implementation_sha256"] = _sha(Path(__file__).read_bytes())
    output = private_output(out, inputs=(input_path,))
    links = report["links"]
    _csv(output / "candidate_links.csv", links, CANDIDATE_FIELDS)
    comparison_fields = [
        "well",
        "site_or_scope",
        "case_id",
        "difficulty",
        "from_day",
        "to_day",
        "from_detection",
        "baseline_method",
        "baseline_status",
        "baseline_to_detection",
        "baseline_score",
        "baseline_flags",
        "baseline_distance_px",
        "status",
        "proposed_to_detection",
        "distance_px",
        "destination_ambiguous",
        "many_to_one_competition",
        "agreement",
        "comparison_reason",
    ]
    _csv(output / "baseline_vs_comparator.csv", links, comparison_fields)
    write_json(output / "benchmark_manifest.json", report)
    counts = report["counts"]
    table = "\n".join(
        f"| {g['case_id']} | {json.dumps(g['link_status_counts'], sort_keys=True)} | {g['missing_days']} | {g['unrecorded_days']} |"
        for g in report["groups"]
    )
    _text(
        output / "comparison.md",
        f"""# Sparse-visit geometry benchmark

Evidence: **{report["evidence_type"]}**. No microscopy was generated or read.
Production source/config snapshot is frozen context only; the production template tracker was not run.
Recorded baseline availability: **{report["baseline_availability"]}**. Missing baseline is not a negative.

{counts["detections"]} detections; {counts["scheduled_pairs"]} scheduled adjacent pairs;
{counts["eligible_visit_pairs"]} registration-eligible pairs; {counts["candidate_links"]} source-anchor rows.
Comparator statuses: {json.dumps(counts["status"], sort_keys=True)}.
Possible colliding destination targets before abstention: {counts["possible_collision_targets"]};
after abstention: {counts["post_abstention_collision_targets"]}.
Agreement denominator: {counts["agreement_denominator"]}; agreement/disagreement counts are
{counts["agreements"]}/{counts["disagreements"]}. These are agreement diagnostics, never accuracy.

Only adjacent scheduled visits are considered. An observed empty frame differs from missing or
unrecorded input. Failed registration/detection QC stays blocked, not an independently verified no-match.
Source detections on Day39 have no forward transition. All 8 transitions/group, including empty
source visits, are accounted in pair_coverage. No same-candidate-ID identity assumption is used.

| Case | Anchor statuses | Explicit missing days | Unrecorded days |
| --- | --- | --- | --- |
{table}

Locked options: {json.dumps(report["options"], sort_keys=True)}.
Image hashes/transform/ownership are receipt declarations, not independent microscope authentication.
Independent precision, recall, false-match, segmentation and tracking accuracy are unavailable/null.
No software pass establishes improvement of sparse biological tracking, reporter ROI purity,
all-nine scientific eligibility, or TMEM106B fibril-core abundance. Main fixture distances are not real neurons.
See benchmark_manifest.json for exact input/population/source/config hashes, preserved raw declarations,
QC distributions and per-case distance summaries. Timing is recorded separately and is not replay-stable.
""",
    )
    elapsed = time.perf_counter() - started
    try:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_units = "bytes" if sys.platform == "darwin" else "KiB (platform ru_maxrss convention)"
    except ImportError:
        peak, peak_units = None, "unavailable"
    _text(
        output / "tests_and_environment.txt",
        f"""Python: {sys.version}
Platform: {platform.platform()}
Input receipt SHA256: {input_hash}
Population SHA256: {report["population_sha256"]}
Comparator SHA256: {report["comparator_implementation_sha256"]}
Options: {json.dumps(report["options"], sort_keys=True)}
Wall seconds (load/validate/compare/output; no production execution): {elapsed:.6f}
Process lifetime peak RSS: {peak} {peak_units}; not benchmark-exclusive allocated memory
Runtime tests: NOT RUN BY BENCHMARK. Actual tester receipts must be supplied separately.
No new dependencies, external model installations, scientific acceptance, or images.
Replay command: python scripts/run_sparse_tracking_benchmark.py --input <same receipt> --expected-input-sha256 {input_hash} --out <new private directory> --max-distance-px {max_distance_px} --ambiguity-margin-px {ambiguity_margin_px}
""",
    )
    return report


def fixture_document():
    """Tiny metadata-only software cases, no images, labels, or production links."""
    doc = {
        "schema_version": SCHEMA,
        "evidence_type": "SOFTWARE_FIXTURE_ONLY",
        "provenance": {
            "run_id": "software-fixture-v1",
            "config_id": "fixed-distance-fixture",
            "config_sha256": _sha(b"software fixture settings v1"),
            "version": "1",
            "receipt_id": "software-only-not-microscope-receipt",
        },
        "selection": {
            "case_ids": ["ordinary", "drift-gate", "crowded", "failed-missing"],
            "limits": "Invented 488 geometry metadata only; no production links or reference truth",
        },
        "sources": [],
        "groups": [],
    }
    for gi, case in enumerate(doc["selection"]["case_ids"]):
        common = "fixture-registered:" + case
        group = {
            "well": f"E{gi + 1:02}",
            "site_or_scope": "fixture:" + case,
            "site_kind": "fixture",
            "case_id": case,
            "difficulty": case,
            "coordinate_frame": common,
            "units": "pixels",
            "shape_yx": [512, 512],
            "frames": [],
        }
        for i, day in enumerate(DAYS):
            if case == "failed-missing" and day == 29:
                continue
            frame = {
                "day": day,
                "time_index": i,
                "status": "observed",
                "registration_qc": "pass",
                "flags": [],
                "detections": [],
            }
            if case == "failed-missing" and day == 16:
                frame.update(
                    status="missing", registration_qc="missing", flags=["FIXTURE_MISSING_VISIT"]
                )
                group["frames"].append(frame)
                continue
            ids = [f"fixture:{case}:{day}:original", f"fixture:{case}:{day}:registered"]
            original_frame = f"fixture-detector:{case}:{day}"
            for sid, frame_id in zip(ids, (original_frame, common)):
                doc["sources"].append(
                    {
                        "id": sid,
                        "sha256": _sha(sid.encode()),
                        "channel": "488",
                        "frame_id": frame_id,
                        "shape_yx": [512, 512],
                        "receipt_id": "fixture identifier hash, not image content",
                    }
                )
            frame.update(
                original_source_id=ids[0],
                original_frame_id=original_frame,
                registered_source_id=ids[1],
                registered_frame_id=common,
                transform={
                    "schema_version": "tmem.spatial_transform.v1",
                    "source_frame": original_frame,
                    "destination_frame": common,
                    "source_image_ids": [ids[0]],
                    "destination_image_ids": [ids[1]],
                    "source_shape_yx": [512, 512],
                    "destination_shape_yx": [512, 512],
                    "convention": "COLUMN_HOMOGENEOUS_XY",
                    "units": "pixels",
                    "matrix": copy.deepcopy(IDENTITY),
                    "evidence": "fixture declaration only",
                    "assurance": "AUTHENTICATED_SOFTWARE_FIXTURE_ONLY",
                },
            )
            positions = [(30 + i, 40)]
            if case == "drift-gate":
                positions = [(30 if i % 2 == 0 else 160, 40)]
            elif case == "crowded":
                positions = [(30, 40), (32, 40)] if i % 2 == 0 else [(31, 40)]
            elif case == "failed-missing":
                if day == 25:
                    positions = []
                elif day == 32:
                    frame.update(registration_qc="fail", flags=["FIXTURE_REGISTRATION_FAILURE"])
            for di, (x, y) in enumerate(positions):
                frame["detections"].append(
                    {
                        "detection_id": f"d{di}",
                        "neuron_candidate_id": f"candidate-{di}",
                        "source_id": ids[1],
                        "frame_id": common,
                        "x_px": x,
                        "y_px": y,
                        "channel": "488",
                        "qc": "pass",
                        "flags": [],
                    }
                )
            group["frames"].append(frame)
        doc["groups"].append(group)
    return validate_bundle(doc)


def make_fixture(path):
    path = plain(path)
    _need(
        path.suffix == ".json"
        and not path.exists()
        and not path.is_relative_to(REPO)
        and not REPO.is_relative_to(path),
        "Require a new private fixture file outside repository",
    )
    _need(path.parent.is_dir(), "Fixture parent directory must already exist")
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8"
    ) as stream:
        json.dump(fixture_document(), stream, indent=2, allow_nan=False)
        stream.write("\n")
    return path
