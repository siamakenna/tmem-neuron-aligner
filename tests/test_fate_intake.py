"""Generated controls for the local fate and temporal readiness interface."""

import csv
import hashlib
import json

import pytest

from tmem_align.delivery import write_json
from tmem_align.fate_intake import check_readiness, generate_readiness
from tmem_align.fate_intake.readiness import CONFIGURATION_SCHEMA, _fixture
from tmem_align.fate_intake.records import blank_fate


def _pin(path):
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _csv(path, rows):
    with path.open("x", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _supplied_format_fixture(folder):
    """Mock native packet receipts entirely from generated inputs for gate tests."""
    folder.mkdir()
    (folder / "images").mkdir()
    seed = folder / "GENERATED_SEED.json"
    write_json(seed, {"kind": "GENERATED_SOFTWARE_CHECK"})
    scope, _, _, _ = _fixture(_pin(seed))
    del scope["synthetic_fixture"]
    scope["frames"] = scope["frames"][:2]
    scope["scope_id"] = "GENERATED_PACKET_FOR_SUPPLIED_FORMAT_CONTROL"
    provenance, roster, artifacts = [], [], {}
    for frame in scope["frames"]:
        frame["case_id"] = "GENERATED_CASE"
        visit = frame["frame_index"]
        y0, x0, y1, x1 = frame["roi_bounds_yxyx"]
        provenance.append({
            "case_id": frame["case_id"], "frame_index": visit,
            **{k: frame[k] for k in ("source_sha256", "source_frame_uid", "mask_array_sha256")},
            "native_selection": json.dumps({"T": visit}), "registered_pixels": "false",
            "registration_applications": 0, "native_bounds_y0_y1_x0_x1": json.dumps([y0, y1, x0, x1]),
            "native_to_crop_offset_yx": json.dumps([-y0, -x0]),
        })
        roster.append({"case_id": frame["case_id"], "frame_index": visit,
                       "observation_uid": frame["observation_uids"][0]})
        for view in ("raw488", "mask488"):
            image = folder / "images" / f"GENERATED_CASE_T{visit}_{view}.png"
            image.write_text("GENERATED TEST BYTES, NEVER DECODED\n")
            artifacts[image.relative_to(folder).as_posix()] = _pin(image)["sha256"]
    provenance_path = folder / "PROVENANCE.csv"
    roster_path = folder / "ROSTER.csv"
    _csv(provenance_path, provenance)
    _csv(roster_path, roster)
    for filename in (provenance_path, roster_path):
        artifacts[filename.name] = _pin(filename)["sha256"]
    packet_path, native_path = folder / "PACKET.json", folder / "NATIVE.json"
    source = scope["frames"][0]["source_sha256"]
    write_json(packet_path, {"status": "COMPLETE_STATIC_BINDING_DIAGNOSTIC", "artifacts": artifacts})
    write_json(native_path, {
        "status": "COMPLETED_NATIVE_UNVALIDATED", "source_sha256": source,
        "source_verification": {"unchanged": True, "before_sha256": source, "after_sha256": source},
        "frames": [dict(f, processing_status="PROCESSED_NATIVE_UNVALIDATED", acquisition_status="ACQUIRED")
                   for f in scope["frames"]],
    })
    scope["authority"] = {name: _pin(path) for name, path in zip(
        ("packet_result", "native_run_result", "provenance", "saved_mask_roster"),
        (packet_path, native_path, provenance_path, roster_path),
    )}
    scope_path, annotations_path = folder / "SCOPE.json", folder / "ANNOTATIONS.json"
    write_json(scope_path, scope)
    write_json(annotations_path, blank_fate(scope))
    cfg = folder / "CONFIG.json"
    write_json(cfg, {"schema": CONFIGURATION_SCHEMA, "scope": _pin(scope_path),
                     "annotations": _pin(annotations_path)})
    return cfg


def test_generated_readiness_retains_true_zero_negative_and_blank(tmp_path):
    out = tmp_path / "generated results"
    result = generate_readiness(out)
    assert result["status"] == "GENERATED_KNOWN_ANSWERS_PASSED"
    assert result["technical_design_requirements_met"] is True
    assert result["model_fitted"] is False
    assert result["verified_time_bound_records"] == 0
    technical = json.loads((out / "TEMPORAL_READINESS.json").read_text())
    assert [r["features"]["nuclear_corrected_mean"] for r in technical["records"]] == [-5, 0]
    assert [r["feature_frame_index"] for r in technical["records"]] == [0, 0]
    assert technical["records"][0]["event_interval"]["exact_event_time"] is False
    assert technical["prediction_accuracy"] is None
    blank = json.loads((out / "BLANK_TEMPORAL_READINESS.json").read_text())
    assert blank["status"] == "UNEVALUATED_NO_INDEPENDENT_OUTCOMES"
    assert blank["records"] == []
    before = _pin(out / "RESULT.json")
    with pytest.raises(FileExistsError):
        generate_readiness(out)
    assert before == _pin(out / "RESULT.json")


def test_supplied_metadata_gate_checks_authority_and_preserves_blank(tmp_path):
    cfg = _supplied_format_fixture(tmp_path / "packet")
    out = tmp_path / "result"
    result = check_readiness(cfg, _pin(cfg)["sha256"], out)
    assert result["status"] == "SUPPLIED_METADATA_CHECKED"
    assert result["authority"]["status"] == "VERIFIED_SOURCE_BOUND_METADATA"
    assert result["reference_status"] == "UNEVALUATED"
    assert result["record_count"] == 0
    assert result["credential_verification"] == "DECLARED_ONLY_NOT_SOFTWARE_VERIFIED"
    assert result["biological_fate_validation"] == "NOT_PERFORMED_BY_SOFTWARE"
    assert result["technical_design_requirements_met"] is None
    assert result["model_fitted"] is False


@pytest.mark.parametrize("bad_file", ["CONFIG.json", "ANNOTATIONS.json", "images/GENERATED_CASE_T0_raw488.png"])
def test_changed_bytes_block_before_readout(tmp_path, bad_file):
    cfg = _supplied_format_fixture(tmp_path / "packet")
    config_sha = _pin(cfg)["sha256"]
    target = cfg.parent / bad_file
    data = target.read_bytes()
    target.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    out = tmp_path / "failure"
    with pytest.raises(ValueError, match="changed|Existing review image"):
        check_readiness(cfg, config_sha, out)
    assert json.loads((out / "RESULT.json").read_text())["status"] == "FAILED_METADATA_CHECK"
    assert not (out / "NORMALIZED_FATE_RECORDS.json").exists()


def test_generated_metadata_cannot_use_supplied_authority_mode(tmp_path):
    mock = tmp_path / "mock"
    generate_readiness(mock)
    cfg = tmp_path / "CONFIG.json"
    write_json(cfg, {"schema": CONFIGURATION_SCHEMA, "scope": _pin(mock / "GENERATED_SCOPE.json"),
                     "annotations": _pin(mock / "GENERATED_ANNOTATIONS.json")})
    out = tmp_path / "failure"
    with pytest.raises(ValueError, match="generated scope"):
        check_readiness(cfg, _pin(cfg)["sha256"], out)
    assert json.loads((out / "RESULT.json").read_text())["status"] == "FAILED_METADATA_CHECK"
