"""Local, file-pinned readiness checks for supplied and generated references."""

import hashlib
import platform
from pathlib import Path

from ..delivery import file_record, write_json
from .authority import verify_authority
from .records import blank_fate, normalize_fate, read_pin
from .reference_import import frame_binding
from .temporal import prepare_temporal_analysis


CONFIGURATION_SCHEMA = "tmem.fate_readiness_configuration.v1"


def _new_output(out):
    path = Path(out).expanduser().absolute()
    path.mkdir(parents=True, mode=0o700, exist_ok=False)
    return path


def _write_results(out, result):
    result["artifacts"] = {
        path.name: file_record(path) for path in sorted(out.iterdir()) if path.is_file()
    }
    result["python_version"] = platform.python_version()
    result["implementation_sha256"] = {
        path.name: file_record(path)["sha256"]
        for path in sorted(Path(__file__).parent.glob("*.py"))
    }
    write_json(out / "RESULT.json", result)
    return result


def _annotation_pins(annotations, timing):
    """The same evidence classes used by the allocated reference validator."""
    for group in annotations.get("identity_groups", []):
        yield from group.get("review_evidence", [])
    for row in annotations.get("records", []):
        for endpoint in ("last_live", "first_dead"):
            if row.get(endpoint):
                yield from row[endpoint].get("evidence", [])
        for cause in row.get("observation_process", []):
            yield from cause.get("evidence", [])
        if row.get("criteria"):
            yield from row["criteria"].get("approval", [])
        if row.get("supersedes"):
            yield row["supersedes"]
    if timing:
        yield from timing.get("evidence", [])


def _check_evidence(annotations, timing):
    verified = set()
    for record in _annotation_pins(annotations, timing):
        key = (record["path"], record["sha256"])
        if key not in verified:
            read_pin(record)
            verified.add(key)
    return len(verified)


def _summary(normalized, temporal):
    rows = normalized["records"]
    return {
        "reference_status": normalized["status"],
        "credential_verification": normalized["credential_verification"],
        "biological_fate_validation": normalized["biological_fate_validation"],
        "record_count": len(rows),
        "supplied_event_records": sum(row["event_observed"] is True for row in rows),
        "supplied_censored_records": sum(row["event_observed"] is False for row in rows),
        "unresolved_records": sum(row["event_observed"] is None for row in rows),
        "verified_time_bound_records": sum(
            row["verified_acquisition_bounds"] is not None for row in rows
        ),
        "temporal_status": temporal["status"] if temporal else "NOT_REQUESTED",
        "technical_design_requirements_met": (
            temporal["technical_design_requirements_met"] if temporal else None
        ),
        "labels_created": False,
        "model_fitted": False,
        "scientific_processing": False,
    }


def check_readiness(configuration, configuration_sha256, out):
    """Screen supplied metadata against the original saved native/report authority.

    A pass means the supplied records and optional design table meet the tested
    software checks. Reviewer credentials and biological endpoints still need
    independent confirmation. The allocated evaluator is a separate operation.
    """
    path = _new_output(out)
    config_pin = {
        "path": str(Path(configuration).expanduser().absolute()),
        "sha256": configuration_sha256,
    }
    result = {
        "schema": "tmem.fate_readiness_result.v1",
        "status": "FAILED_METADATA_CHECK",
        "scope_kind": "SUPPLIED_METADATA_CHECK",
        "configuration": config_pin,
        "labels_created": False,
        "model_fitted": False,
        "scientific_processing": False,
    }
    try:
        config = read_pin(config_pin)
        allowed = {"schema", "scope", "annotations", "timing_authority", "native_rows", "design"}
        if (not isinstance(config, dict) or config.get("schema") != CONFIGURATION_SCHEMA
                or not {"scope", "annotations"} <= config.keys() or config.keys() - allowed):
            raise ValueError("Expected a pinned fate-readiness configuration")
        if ("native_rows" in config) != ("design" in config):
            raise ValueError("Supply native_rows and design together or omit both")
        inputs = {key: read_pin(pin) for key, pin in config.items() if key != "schema"}
        scope, annotations = inputs["scope"], inputs["annotations"]
        if scope.get("synthetic_fixture") is True:
            raise ValueError("A generated scope cannot enter the supplied-record authority gate")
        timing = inputs.get("timing_authority")
        normalized = normalize_fate(scope, annotations, timing)
        result["authority"] = verify_authority(scope)
        result["review_evidence_pins_checked"] = _check_evidence(annotations, timing)
        temporal = None
        if "design" in inputs:
            temporal = prepare_temporal_analysis(
                scope, annotations, inputs["native_rows"], design=inputs["design"],
                timing_authority=timing,
            )
        result["inputs"] = {key: pin for key, pin in config.items() if key != "schema"}
        write_json(path / "NORMALIZED_FATE_RECORDS.json", normalized)
        if temporal is not None:
            write_json(path / "TEMPORAL_READINESS.json", temporal)
        result.update(_summary(normalized, temporal), status="SUPPLIED_METADATA_CHECKED")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
        result["error"] = str(error)
        _write_results(path, result)
        raise ValueError(f"Fate readiness blocked. See {path / 'RESULT.json'}: {error}") from error
    return _write_results(path, result)


def _fixed_digest(label):
    return hashlib.sha256(label.encode("ascii")).hexdigest()


def _fixture(evidence):
    frames, native = [], []
    for source in ("GENERATED_A", "GENERATED_B"):
        for visit in (0, 1):
            frame_id = f"{source}:T{visit}"
            mask = _fixed_digest(frame_id + "mask")
            uid = "F" + _fixed_digest(frame_id + "frame")
            observation = f"{uid}:M{mask}:L1"
            frame = {
                "frame_id": frame_id, "source_id": source, "source_sha256": _fixed_digest(source),
                "source_frame_uid": uid, "frame_index": visit,
                "raw488_typed_array_sha256": _fixed_digest(frame_id + "raw"),
                "mask_array_sha256": mask, "image_shape_yx": [20, 20],
                "roi_bounds_yxyx": [2, 3, 18, 17], "crop_origin_yx": [2, 3],
                "axes": "YX", "coordinate_frame": "raw", "evaluation_role": "EVALUATION",
                "observation_uids": [observation],
            }
            frames.append(frame)
            native.append({
                **frame_binding(frame), "observation_uid": observation,
                "detection_label": 1, "track_uid": source + ":GENERATED_TRACE",
                "well": source, "nuclear_area_px": 4,
                "nuclear_corrected_mean": (-5.0 if source == "GENERATED_A" else 0.0)
                if visit == 0 else 99999.0,
            })
    scope = {
        "schema": "tmem.reference_scope.v1", "scope_id": "GENERATED_REFERENCE_METADATA",
        "selection_role": "EVALUATION", "synthetic_fixture": True,
        "authority": {key: evidence for key in ("packet_result", "provenance", "saved_mask_roster")},
        "frames": frames, "pairs": [],
    }
    annotations = blank_fate(scope)
    session = "GENERATED_SESSION_NO_REAL_REVIEWER"
    annotations["sessions"].append({
        "session_id": session, "reviewer_id": "GENERATED_CONTRACT_FIXTURE",
        "reviewer_kind": "HUMAN", "qualification_status": "DECLARED_QUALIFIED",
        "qualification_record": "GENERATED_SOFTWARE_CONTROL_NO_REAL_CREDENTIALS",
        "reviewed_at": "2000-01-03T01:00:00+00:00", "locked_at": "2000-01-03T01:01:00+00:00",
        "elapsed_minutes": 0,
    })
    for pair in (frames[:2], frames[2:]):
        first, final = pair
        source = first["source_id"]
        annotations["grouping"][source].update(
            well=source, culture_id=source + ":CULTURE", biological_replicate_id=source + ":REP"
        )
        members = [dict(frame_binding(f), observation_uids=f["observation_uids"]) for f in pair]
        annotations["identity_groups"].append({
            "identity_group_id": source, "source_id": source, "source_sha256": first["source_sha256"],
            "status": "REVIEWED_RELIABLE_FOR_DEFINED_WINDOW", "frames": members,
            "session_id": session, "review_evidence": [evidence], "red_used_for_identity": False,
        })
        interval = source == "GENERATED_A"
        annotations["records"].append({
            "record_id": source, "identity_group_id": source, "review_status": "REVIEWED",
            "session_id": session, "fate_state": "REVIEWED_DEATH" if interval else "OBSERVED_ALIVE",
            "last_live": dict(members[0 if interval else 1], evidence=[evidence]),
            "first_dead": dict(members[1], evidence=[evidence]) if interval else None,
            "observation_process": [] if interval else [{
                "frame_id": final["frame_id"], "state": "END_OF_OBSERVATION",
                "followup_scope": "DECLARED_IDENTITY_WINDOW", "reason": "GENERATED_FOLLOWUP_END",
                "evidence": [evidence],
            }],
            "censoring": "INTERVAL_EVENT" if interval else "RIGHT_CENSORED",
            "censor_reason": None if interval else "GENERATED_FOLLOWUP_END",
            "time_basis": "FRAME_INDEX", "death_time_is_exact": False,
            "criteria": {"criterion_id": "GENERATED_INDEPENDENT_ENDPOINT_CONTROL",
                         "approval": [evidence], "red_is_sole_evidence": False,
                         "reporter_used_to_define_endpoint": False, "reporter_is_predictor": True},
        })
    design = {
        "schema": "tmem.temporal_prediction_design.v1", "design_id": "GENERATED_DESIGN",
        "time_basis": "FRAME_INDEX", "landmark_frame_index": 0, "minimum_lag_frames": 0,
        "features": ["nuclear_corrected_mean", "nuclear_area_px"],
        "partition_unit": "biological_replicate_id",
        "source_partitions": {"GENERATED_A": "development", "GENERATED_B": "evaluation"},
        "minimum_independent_units": 2,
    }
    return scope, annotations, native, design


def generate_readiness(out):
    """Write a generated fate and pre-event feature walkthrough without model fitting."""
    path = _new_output(out)
    evidence = path / "GENERATED_EVIDENCE.json"
    write_json(evidence, {"scope": "GENERATED_SOFTWARE_CONTROL_NO_IMAGES_NO_REAL_REVIEWER"})
    scope, annotations, rows, design = _fixture({
        "path": str(evidence), "sha256": file_record(evidence)["sha256"],
    })
    blank = blank_fate(scope)
    normalized = normalize_fate(scope, annotations)
    temporal = prepare_temporal_analysis(scope, annotations, rows, design=design)
    blank_temporal = prepare_temporal_analysis(scope, blank, [], design=design)
    if (not temporal["technical_design_requirements_met"] or blank_temporal["records"]
            or [(r["event_observed"], r["feature_frame_index"],
                 r["features"]["nuclear_corrected_mean"]) for r in temporal["records"]]
            != [(True, 0, -5.0), (False, 0, 0.0)]):
        raise ValueError("Generated reference or leakage-control expectations failed")
    for name, record in (
        ("GENERATED_SCOPE.json", scope), ("GENERATED_ANNOTATIONS.json", annotations),
        ("GENERATED_NATIVE_ROWS.json", rows), ("GENERATED_DESIGN.json", design),
        ("NORMALIZED_FATE_RECORDS.json", normalized), ("TEMPORAL_READINESS.json", temporal),
        ("BLANK_TEMPORAL_READINESS.json", blank_temporal),
    ):
        write_json(path / name, record)
    return _write_results(path, {
        "schema": "tmem.fate_readiness_result.v1", "status": "GENERATED_KNOWN_ANSWERS_PASSED",
        "scope_kind": "GENERATED_CONTROL_ONLY", "blank_status": blank_temporal["status"],
        **_summary(normalized, temporal),
    })
