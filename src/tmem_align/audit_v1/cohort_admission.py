"""Gate exact adjacent 488 metadata comparisons without executing tracking."""

import hashlib
import json
import os
import re
import stat
from collections import defaultdict
from itertools import pairwise
from pathlib import Path

from . import sparse_tracking_benchmark as sparse
from .full_plate import plain, private_output

EVIDENCE_SCHEMA = "tmem.cohort_admission_evidence.v1"
MANIFEST_SCHEMA = "tmem.cohort_admission_manifest.v1"
CHECKS = (
    "acquisition_and_selectors",
    "physical_fov",
    "registered_lineage",
    "registration_and_image_quality",
    "detection_roster",
    "exact_local_488_authorization",
)
STATUSES = ("VERIFIED", "INCOMPLETE", "BLOCKED", "NOT_EVALUATED")
BASELINE_OUTCOMES = ("PROPOSED", "NO_CANDIDATE", "ABSTAINED")
TRACKER_PATH = "scripts/make_soma_anchored_bbox_movies_v2.py"
CONFIG_PATH = "configs/unified_tmem_frozen.json"
_AXIS = r"(?:NA|0|[1-9][0-9]*)"
_SELECTOR = re.compile(
    rf"series={_AXIS};scene={_AXIS};position={_AXIS};t={_AXIS};z={_AXIS};c=(?:0|[1-9][0-9]*)"
)
_UNKNOWN = {
    "UNKNOWN",
    "UNVERIFIED",
    "NA",
    "N/A",
    "NONE",
    "NULL",
    "MISSING",
    "NOT_EVALUATED",
    "NOT_FOUND",
    "UNAVAILABLE",
    "UNRESOLVED",
    "UNSPECIFIED",
}


def _need(condition, reason):
    if not condition:
        raise ValueError(reason)


def _known(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 512
        and value == value.strip()
        and value.upper() not in _UNKNOWN
        and not re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", value)
    )


def _selector(source):
    value = source.get("selector")
    return _known(value) and _SELECTOR.fullmatch(value) is not None


def _exact(record, fields, name):
    _need(isinstance(record, dict) and set(record) == set(fields), f"Invalid {name} fields")


def _key(record):
    return record["well"], record["site_or_scope"], record["day"]


def _digest_json(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _evidence(document, bundle, population):
    _exact(
        document,
        (
            "schema_version",
            "evidence_type",
            "experiment_id",
            "plate_id",
            "population_sha256",
            "visits",
        ),
        "evidence",
    )
    _need(document["schema_version"] == EVIDENCE_SCHEMA, "Invalid admission evidence schema")
    _need(document["evidence_type"] == bundle["evidence_type"], "Admission evidence kind mismatch")
    _need(document["population_sha256"] == population, "Admission evidence population mismatch")
    _need(
        all(_known(document[k]) for k in ("experiment_id", "plate_id")), "Unknown experiment/plate"
    )
    records = document["visits"]
    _need(
        isinstance(records, list) and len(records) <= sparse.MAX_GROUPS * len(sparse.DAYS),
        "Invalid/bounded admission evidence visits",
    )
    group_keys = {(g["well"], g["site_or_scope"]) for g in bundle["groups"]}
    visits = {}
    for record in records:
        _exact(
            record, ("well", "site_or_scope", "day", "acquisition_id", "checks"), "evidence visit"
        )
        _need(
            all(_known(record[k]) for k in ("well", "site_or_scope"))
            and type(record["day"]) is int
            and record["day"] in sparse.DAYS,
            "Invalid evidence visit identity",
        )
        key = _key(record)
        _need(key[:2] in group_keys, "Unknown evidence group")
        _need(key not in visits, "Duplicate evidence visit")
        acquisition = record["acquisition_id"]
        _need(acquisition is None or _known(acquisition), "Unknown evidence acquisition ID")
        checks = record["checks"]
        _need(
            isinstance(checks, dict) and not set(checks) - set(CHECKS), "Unsupported evidence check"
        )
        for check in checks.values():
            _exact(check, ("status", "receipt_ref"), "evidence check")
            _need(check["status"] in STATUSES, "Invalid evidence check status")
            ref = check["receipt_ref"]
            _need(
                _known(ref) or (ref is None and check["status"] != "VERIFIED"),
                "Invalid or missing evidence receipt reference",
            )
        visits[key] = record
    return visits


def _source(sources, frame, role):
    return sources[(frame[f"{role}_source_id"], frame[f"{role}_frame_id"])]


def _visit(group, day, frame, record, sources, authentic):
    incomplete, blocked = [], []
    if frame is None:
        incomplete.append("FRAME_UNRECORDED")
    elif frame["status"] == "missing":
        blocked.append("FRAME_MISSING")
    else:
        qc = frame["registration_qc"]
        if qc == "fail":
            blocked.append("REGISTRATION_QC_FAILED")
        elif qc != "pass":
            incomplete.append("REGISTRATION_QC_" + qc.upper())
        if authentic:
            if group["site_kind"] != "physical-site" or not _known(group["site_or_scope"]):
                incomplete.append("PHYSICAL_SCOPE_UNRESOLVED")
            for role in ("original", "registered"):
                source = _source(sources, frame, role)
                if not _known(source.get("container_id")):
                    incomplete.append(role.upper() + "_CONTAINER_ID_MISSING")
                if not _selector(source):
                    incomplete.append(role.upper() + "_SELECTOR_MISSING_OR_UNSUPPORTED")
    if record is None:
        incomplete.append("VISIT_EVIDENCE_MISSING")
    if record is None or record["acquisition_id"] is None:
        incomplete.append("ACQUISITION_ID_MISSING")
    checks = record["checks"] if record else {}
    for name in CHECKS:
        check = checks.get(name)
        if check is None:
            incomplete.append(name.upper() + "_MISSING")
        elif check["status"] == "BLOCKED":
            blocked.append(name.upper() + "_BLOCKED")
        elif check["status"] != "VERIFIED":
            incomplete.append(name.upper() + "_" + check["status"])
    detections = frame["detections"] if frame else []
    return {
        "well": group["well"],
        "site_or_scope": group["site_or_scope"],
        "site_kind": group["site_kind"],
        "day": day,
        "frame_status": frame["status"] if frame else "unrecorded",
        "registration_qc": frame["registration_qc"] if frame else None,
        "acquisition_id": record["acquisition_id"] if record else None,
        "checks": checks,
        "detection_count": len(detections),
        "passing_detection_count": sum(row["qc"] == "pass" for row in detections),
        "status": "BLOCKED" if blocked else "INCOMPLETE" if incomplete else "VERIFIED",
        "reasons": sorted(blocked + incomplete),
        "method_status": "NOT_EVALUATED",
    }


def _baseline(bundle, authentic):
    baseline = bundle.get("baseline")
    reason = None
    snapshot = None
    expected = "RECORDED_PRODUCTION" if authentic else "FIXTURE_CONTROL_NOT_PRODUCTION"
    if baseline is None:
        reason = "MATCHED_BASELINE_MISSING"
    elif baseline["method"] != expected:
        reason = "MATCHED_BASELINE_WRONG_KIND"
    elif authentic:
        snapshot = sparse.baseline_snapshot()
        hashes = snapshot["file_sha256"]
        if not _known(baseline.get("provenance_id")):
            reason = "PRODUCTION_PROVENANCE_ID_MISSING"
        elif (
            baseline["implementation_sha256"] != hashes[TRACKER_PATH]
            or baseline["config_sha256"] != hashes[CONFIG_PATH]
        ):
            reason = "PRODUCTION_SNAPSHOT_MISMATCH"
    links = (
        {
            (row["well"], row["site_or_scope"], row["from_day"], row["from_detection"]): row
            for row in baseline["links"]
        }
        if baseline
        else {}
    )
    context = {k: v for k, v in baseline.items() if k != "links"} if baseline else None
    return (
        links,
        reason,
        {
            "declared": context,
            "normalized_baseline_sha256": _digest_json(baseline) if baseline else None,
            "frozen_file_sha256": snapshot["file_sha256"] if snapshot else None,
            "status": (
                "VERIFIED"
                if reason is None
                else "BLOCKED"
                if reason.endswith(("MISMATCH", "WRONG_KIND"))
                else "INCOMPLETE"
            ),
            "reason": reason,
            "executed_here": False,
        },
    )


def _pair(start, end, from_frame, to_frame, links, baseline):
    scope = start["well"], start["site_or_scope"]
    left, right = start["status"], end["status"]
    incomplete, blocked = [], []
    if left != "VERIFIED" or right != "VERIFIED":
        for label, row in (("FROM", start), ("TO", end)):
            if row["status"] != "VERIFIED":
                reasons = blocked if row["status"] == "BLOCKED" else incomplete
                reasons.extend(f"{label}:{reason}" for reason in row["reasons"])
    else:
        left_detections = {d["detection_id"] for d in from_frame["detections"] if d["qc"] == "pass"}
        right_detections = {d["detection_id"] for d in to_frame["detections"] if d["qc"] == "pass"}
        if not left_detections:
            blocked.append("NO_PASSING_SOURCE_DETECTIONS")
        if to_frame["detections"] and not right_detections:
            blocked.append("NONEMPTY_DESTINATION_ALL_DETECTIONS_QC_FAILED")
        if baseline["reason"] is not None:
            reasons = blocked if baseline["status"] == "BLOCKED" else incomplete
            reasons.append(baseline["reason"])
        elif not blocked:
            for detection in left_detections:
                row = links.get((*scope, start["day"], detection))
                if row is None:
                    incomplete.append("MATCHED_BASELINE_ANCHOR_MISSING")
                elif row["status"] not in BASELINE_OUTCOMES:
                    blocked.append("MATCHED_BASELINE_ANCHOR_" + row["status"])
                elif row["status"] == "PROPOSED" and row["to_detection"] not in right_detections:
                    blocked.append("MATCHED_BASELINE_DESTINATION_QC_FAILED")
    return {
        "well": scope[0],
        "site_or_scope": scope[1],
        "from_day": start["day"],
        "to_day": end["day"],
        "status": "BLOCKED" if blocked else "INCOMPLETE" if incomplete else "VERIFIED",
        "reasons": sorted(set(blocked + incomplete)),
        "destination_observed_empty": end["frame_status"] == "observed"
        and end["checks"].get("detection_roster", {}).get("status") == "VERIFIED"
        and end["detection_count"] == 0,
        "method_status": "NOT_EVALUATED",
    }


def evaluate(bundle, evidence):
    """Evaluate declarations only; in-memory success is not input file verification."""
    bundle = sparse.validate_bundle(bundle)
    population = sparse.population_digest(bundle)
    attestations = _evidence(evidence, bundle, population)
    authentic = bundle["evidence_type"] == "AUTHENTIC_SOURCE_METADATA"
    sources = {(row["id"], row["frame_id"]): row for row in bundle["sources"]}
    frames, visits, aliases = {}, {}, defaultdict(list)
    for group in bundle["groups"]:
        scope = group["well"], group["site_or_scope"]
        by_day = {frame["day"]: frame for frame in group["frames"]}
        for day in sparse.DAYS:
            key = (*scope, day)
            record, frame = attestations.get(key), by_day.get(day)
            frames[key] = frame
            visits[key] = _visit(group, day, frame, record, sources, authentic)
            if (
                authentic
                and record
                and record["acquisition_id"]
                and frame
                and frame["status"] == "observed"
            ):
                original = _source(sources, frame, "original")
                if _selector(original):
                    aliases[
                        (record["acquisition_id"], original["sha256"], original["selector"])
                    ].append(key)
    for keys in aliases.values():
        if len(keys) > 1:
            for key in keys:
                visits[key]["status"] = "BLOCKED"
                visits[key]["reasons"] = sorted(
                    visits[key]["reasons"] + ["DUPLICATE_ACQUISITION_OBSERVATION"]
                )
    links, _, baseline = _baseline(bundle, authentic)
    pairs = []
    for group in bundle["groups"]:
        scope = group["well"], group["site_or_scope"]
        for left_day, right_day in pairwise(sparse.DAYS):
            left, right = (*scope, left_day), (*scope, right_day)
            pairs.append(
                _pair(visits[left], visits[right], frames[left], frames[right], links, baseline)
            )
    admitted = [
        (row["well"], row["site_or_scope"], row["from_day"], row["to_day"])
        for row in pairs
        if row["status"] == "VERIFIED"
    ]
    endpoints = {(w, s, day) for w, s, start, end in admitted for day in (start, end)}
    counts = {
        "wells": len({row[0] for row in admitted}),
        "locations": len({row[:2] for row in admitted}),
        "visits": len(endpoints),
        "pairs": len(admitted),
    }
    zero = dict.fromkeys(counts, 0)
    normalized_evidence = {**evidence, "visits": [attestations[k] for k in sorted(attestations)]}
    evidence_digest = _digest_json(normalized_evidence)
    cohort_sha256 = _digest_json(
        {
            "schema_version": MANIFEST_SCHEMA,
            "population_sha256": population,
            "normalized_evidence_sha256": evidence_digest,
            "baseline": baseline,
            "admitted_pairs": admitted,
        }
    )
    return {
        "schema_version": MANIFEST_SCHEMA,
        "evidence_type": bundle["evidence_type"],
        "experiment_id": evidence["experiment_id"],
        "plate_id": evidence["plate_id"],
        "input_lock": "NOT_EVALUATED",
        "population_sha256": population,
        "normalized_evidence_sha256": evidence_digest,
        "cohort_sha256": cohort_sha256,
        "baseline": baseline,
        "declared": {"groups": len(bundle["groups"]), "visits": len(visits), "pairs": len(pairs)},
        "visits": list(visits.values()),
        "pairs": pairs,
        "admitted_pairs": admitted,
        "authentic_admitted": counts if authentic else zero,
        "fixture_control_admitted": zero if authentic else counts,
        "authentic_multiwell_admission": "VERIFIED"
        if authentic and counts["wells"] >= 2
        else "BLOCKED",
        "authentic_method_comparison": "NOT_EVALUATED",
        "assurance": "DECLARED_EVIDENCE_CHECKS_ONLY_NOT_PHYSICAL_AUTHENTICATION_OR_NEW_PERMISSION",
    }


def _read_locked(path, expected):
    _need(
        isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected) is not None,
        "Require a lowercase expected input SHA-256",
    )
    path = plain(path)
    _need(path.suffix == ".json", "Require a .json metadata input")
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        _need(
            stat.S_ISREG(info.st_mode) and info.st_size <= sparse.CAP_BYTES,
            "Require bounded regular metadata file",
        )
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            data = stream.read(sparse.CAP_BYTES + 1)
    finally:
        os.close(descriptor)
    _need(len(data) <= sparse.CAP_BYTES, "Metadata input exceeds cap")
    digest = hashlib.sha256(data).hexdigest()
    _need(digest == expected, "Input SHA-256 mismatch")
    return json.loads(
        data.decode("utf-8-sig"),
        object_pairs_hook=sparse._unique_object,
        parse_constant=sparse._invalid_constant,
    ), digest


def run(
    bundle_path, evidence_path, output_dir, *, expected_bundle_sha256, expected_evidence_sha256
):
    """Verify two exact file locks and write only a private cohort manifest."""
    bundle, bundle_hash = _read_locked(bundle_path, expected_bundle_sha256)
    evidence, evidence_hash = _read_locked(evidence_path, expected_evidence_sha256)
    report = evaluate(bundle, evidence)
    report.update(
        input_lock="VERIFIED",
        bundle_sha256=bundle_hash,
        evidence_sha256=evidence_hash,
        implementation_sha256={
            "cohort_admission": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "sparse_tracking_benchmark": hashlib.sha256(
                Path(sparse.__file__).read_bytes()
            ).hexdigest(),
        },
    )
    # Serialize first so malformed data cannot allocate a destination.
    content = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
    output = private_output(output_dir, inputs=(bundle_path, evidence_path))
    with os.fdopen(
        os.open(
            output / "MULTIWELL_COHORT_MANIFEST.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
        ),
        "w",
        encoding="utf-8",
    ) as stream:
        stream.write(content)
    return report
