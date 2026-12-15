"""Synthetic receipt controls only; no pixels, production links, or biology."""

import copy
import csv
import hashlib
import json
import stat
import subprocess
import sys
from itertools import pairwise
from pathlib import Path

import pytest

from tmem_align.audit_v1 import sparse_tracking_benchmark as sparse

REPO = Path(__file__).resolve().parents[2]
CLI = REPO / "scripts" / "run_sparse_tracking_benchmark.py"
DAYS = [8, 12, 16, 20, 25, 29, 32, 36, 39]


def scope(doc, case="ordinary"):
    return next(group for group in doc["groups"] if group["case_id"] == case)


def visit(doc, day, case="ordinary"):
    return next(frame for frame in scope(doc, case)["frames"] if frame["day"] == day)


def row(report, case="ordinary", day=8, detection="d0"):
    return next(
        link
        for link in report["links"]
        if (link["case_id"], link["from_day"], link["from_detection"]) == (case, day, detection)
    )


def receipt(path, document):
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def baseline(doc, *links):
    doc["baseline"] = {
        "method": "FIXTURE_CONTROL_NOT_PRODUCTION",
        "implementation_sha256": "a" * 64,
        "config_sha256": "b" * 64,
        "population_sha256": sparse.population_digest(doc),
        "links": list(links),
    }
    return doc


def control(doc, case="ordinary", detection="d0", status="PROPOSED", target="d0"):
    group = scope(doc, case)
    return {
        "well": group["well"],
        "site_or_scope": group["site_or_scope"],
        "from_day": 8,
        "to_day": 12,
        "from_detection": detection,
        "to_detection": target,
        "status": status,
        "score": 0.75,
        "flags": ["FIXTURE"],
    }


def set_path(doc, path, value):
    target = doc
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = value


def test_fixture_coverage_and_exclusions_are_not_scientific_truth():
    result = sparse.compare(sparse.fixture_document())
    counts = result["counts"]
    assert result["expected_days"] == DAYS
    assert result["evidence_type"] == "SOFTWARE_FIXTURE_ONLY"
    assert result["baseline_availability"] == "UNAVAILABLE"
    assert result["accepted_ids"] == [] and not result["scientific_inference_ready"]
    assert all(
        result[k] is None
        for k in (
            "precision",
            "recall",
            "false_match_rate",
            "segmentation_accuracy",
            "tracking_accuracy",
        )
    )
    assert counts["scheduled_pairs"] == 32
    assert counts["eligible_visit_pairs"] == 27
    assert counts["candidate_links"] == 33
    assert counts["status"] == {"PROPOSED": 10, "ABSTAINED": 12, "NO_CANDIDATE": 9, "BLOCKED": 2}
    assert counts["possible_collision_targets"] == 4
    assert counts["post_abstention_collision_targets"] == 0
    assert counts["agreement_denominator"] == 0
    assert counts["agreements"] is counts["disagreements"] is None
    assert all(link["agreement"] is None for link in result["links"])
    for case in ("ordinary", "drift-gate", "crowded", "failed-missing"):
        assert [
            (pair["from_day"], pair["to_day"])
            for pair in result["pair_coverage"]
            if pair["case_id"] == case
        ] == list(pairwise(DAYS))
    failed = next(group for group in result["groups"] if group["case_id"] == "failed-missing")
    assert failed["missing_days"] == [16]
    assert failed["unrecorded_days"] == [29]
    assert failed["observed_zero_detection_days"] == [25]
    assert row(result, "failed-missing", 12)["reason"] == "MISSING_DESTINATION_VISIT"
    assert row(result, "failed-missing", 20)["status"] == "NO_CANDIDATE"
    assert row(result, "failed-missing", 32)["reason"] == "REGISTRATION_QC_BLOCKED"
    assert row(result, "crowded")["reason"] == "MANY_TO_ONE_COMPETITION"
    assert row(result, "crowded", 12)["reason"] == "AMBIGUOUS_DESTINATION"


def test_transform_requires_identity_in_shared_coordinate_frame_across_image_ids():
    doc = sparse.fixture_document()
    frame = visit(doc, 8)
    original = next(
        source for source in doc["sources"] if source["id"] == frame["original_source_id"]
    )
    transform = frame["transform"]
    assert frame["original_source_id"] != frame["registered_source_id"]
    assert frame["original_frame_id"] != frame["registered_frame_id"]

    transform["matrix"] = [[1, 0, 1], [0, 1, 0], [0, 0, 1]]
    assert row(sparse.compare(doc))["status"] == "PROPOSED"

    original["frame_id"] = frame["registered_frame_id"]
    frame["original_frame_id"] = original["frame_id"]
    transform["source_frame"] = original["frame_id"]
    with pytest.raises(ValueError, match="Nonidentity transform of the same exact frame"):
        sparse.compare(doc)

    transform["matrix"] = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    assert row(sparse.compare(doc))["status"] == "PROPOSED"


def indexed_observation(doc, day, role="registered"):
    frame = visit(doc, day)
    return next(
        source
        for source in doc["sources"]
        if (source["id"], source["frame_id"])
        == (frame[f"{role}_source_id"], frame[f"{role}_frame_id"])
    )


@pytest.mark.parametrize("role", ["original", "registered"])
def test_repeated_indexed_observation_cannot_cross_visits(role):
    doc = sparse.fixture_document()
    first = indexed_observation(doc, 8, role)
    second = indexed_observation(doc, 12, role)
    assert first["id"] != second["id"]
    first.update(container_id="fixture-stack", selector="T0:C488")
    second.update(
        container_id=first["container_id"], selector=first["selector"], sha256=first["sha256"]
    )
    with pytest.raises(
        ValueError, match="Indexed observation reused across different group or day"
    ):
        sparse.compare(doc)


def test_indexed_observations_with_distinct_selectors_share_stack():
    doc = sparse.fixture_document()
    first = indexed_observation(doc, 8)
    second = indexed_observation(doc, 12)
    first.update(container_id="fixture-stack", selector="T0:C488:S0:Z0")
    second.update(container_id="fixture-stack", selector="T1:C488:S0:Z0", sha256=first["sha256"])
    assert row(sparse.compare(doc))["status"] == "PROPOSED"


def test_indexed_observations_with_same_selector_in_distinct_acquisitions():
    doc = sparse.fixture_document()
    first = indexed_observation(doc, 8)
    second = indexed_observation(doc, 12)
    first.update(container_id="fixture-acquisition-a", selector="T0:C488")
    second.update(container_id="fixture-acquisition-b", selector="T0:C488", sha256=first["sha256"])
    assert row(sparse.compare(doc))["status"] == "PROPOSED"


def test_indexed_observation_allows_original_and_registered_lineage_at_same_visit():
    doc = sparse.fixture_document()
    original = indexed_observation(doc, 8, "original")
    registered = indexed_observation(doc, 8)
    original.update(container_id="fixture-stack", selector="T0:C488")
    registered.update(container_id="fixture-stack", selector="T0:C488", sha256=original["sha256"])
    frame = visit(doc, 8)
    frame["transform"]["matrix"] = [[1, 0, 1], [0, 1, 0], [0, 0, 1]]
    result = row(sparse.compare(doc))
    assert result["status"] == "PROPOSED"
    assert result["source_transform"] == frame["transform"]


def test_container_declaration_requires_indexed_selector():
    doc = sparse.fixture_document()
    indexed_observation(doc, 8)["container_id"] = "fixture-stack"
    with pytest.raises(ValueError, match="Container-backed source requires an indexed selector"):
        sparse.compare(doc)


def test_finite_affine_coefficients_cannot_overflow_source_projection():
    doc = sparse.fixture_document()
    frame = visit(doc, 8)
    frame["transform"]["matrix"] = [[1e308, 0, 0], [0, 1e-308, 0], [0, 0, 1]]
    with pytest.raises(ValueError, match="Nonfinite affine projection"):
        sparse.compare(doc)

    frame["transform"]["matrix"] = [[1, 0, 3], [0, 1, -2], [0, 0, 1]]
    assert row(sparse.compare(doc))["status"] == "PROPOSED"


def test_invalid_unicode_receipt_is_rejected_before_output_creation(tmp_path):
    doc = sparse.fixture_document()
    visit(doc, 8)["detections"][0]["detection_id"] = "\ud800"
    bad = receipt(tmp_path / "bad.json", doc)
    out = tmp_path / "bad-out"
    with pytest.raises(ValueError, match="Invalid Unicode scalar"):
        sparse.run(bad, out)
    assert not out.exists()

    visit(doc, 8)["detections"][0]["detection_id"] = "soma-\U0001f9e0"
    good = receipt(tmp_path / "good.json", doc)
    report = sparse.run(good, tmp_path / "good-out")
    assert row(report, detection="soma-\U0001f9e0")["status"] == "PROPOSED"


def test_gate_and_tie_boundaries_and_ignoring_scores():
    doc = sparse.fixture_document()
    source = visit(doc, 8)["detections"][0]
    future = visit(doc, 12)["detections"]
    future[0].update(x_px=40, score=-100, score_kind="template correlation")
    future.append(
        {
            **future[0],
            "detection_id": "decoy",
            "neuron_candidate_id": "decoy",
            "x_px": 42,
            "score": 100,
        }
    )
    source.update(score=999, score_kind="template correlation")
    assert row(sparse.compare(doc, max_distance_px=9))["status"] == "NO_CANDIDATE"
    at_gate = row(sparse.compare(doc, max_distance_px=10, ambiguity_margin_px=2))
    assert at_gate["status"] == "PROPOSED" and at_gate["distance_px"] == 10
    tie = row(sparse.compare(doc, max_distance_px=12, ambiguity_margin_px=2))
    assert tie["status"] == "ABSTAINED" and tie["runner_up_gap_px"] == 2
    clear = row(sparse.compare(doc, max_distance_px=12, ambiguity_margin_px=1.99))
    assert clear["proposed_to_detection"] == "d0"
    future[0]["qc"] = "fail"
    assert row(sparse.compare(doc, max_distance_px=12))["proposed_to_detection"] == "decoy"
    future[1]["qc"] = "unclear"
    assert row(sparse.compare(doc))["reason"] == "DESTINATION_DETECTION_QC_BLOCKED"
    source["qc"] = "fail"
    assert row(sparse.compare(doc))["reason"] == "SOURCE_DETECTION_QC_BLOCKED"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("max_distance_px", 0),
        ("max_distance_px", True),
        ("max_distance_px", float("nan")),
        ("ambiguity_margin_px", -1),
        ("ambiguity_margin_px", float("inf")),
    ],
)
def test_invalid_distance_parameters(key, value):
    with pytest.raises(ValueError, match="distance gate"):
        sparse.compare(sparse.fixture_document(), **{key: value})


@pytest.mark.parametrize(
    ("record", "path", "value", "error"),
    [
        ("group", ("units",), "microns", "frame/units"),
        ("group", ("coordinate_frame",), "unbound frame", "Mixed registered"),
        ("frame", ("time_index",), True, "visit ordering"),
        ("frame", ("time_index",), 8, "visit ordering"),
        ("frame", ("original_source_id",), "missing-original", "Unknown frame source"),
        ("frame", ("transform", "source_image_ids"), ["wrong"], "endpoint"),
        ("frame", ("transform", "destination_shape_yx"), [1, 2], "endpoint"),
        ("frame", ("transform", "matrix"), [[True, 0, 0], [0, 1, 0], [0, 0, 1]], "matrix"),
        ("frame", ("transform", "matrix"), [[1, 0, 0], [0, 0, 0], [0, 0, 1]], "Singular"),
        ("frame", ("transform", "matrix"), [[1, 0, 0], [0, 1, 0], [1, 0, 1]], "Perspective"),
        ("detection", ("channel",), "561", "source/frame/channel"),
        ("detection", ("frame_id",), "local crop", "source/frame/channel"),
        ("detection", ("source_id",), "wrong source", "source/frame/channel"),
        ("detection", ("y_px",), 512, "outside image bounds"),
        ("detection", ("x_px",), True, "outside image bounds"),
        ("detection", ("phenotype_intensity",), 99, "Reporter-derived"),
        ("detection", ("score",), 1, "explicit score kind"),
        ("source", ("channel",), "561", "source/frame/channel"),
        ("source", ("sha256",), "not-a-digest", "source/frame/channel"),
    ],
)
def test_receipt_validation_at_direct_api(record, path, value, error):
    doc = sparse.fixture_document()
    records = {
        "group": scope(doc),
        "frame": visit(doc, 8),
        "detection": visit(doc, 8)["detections"][0],
        "source": doc["sources"][0],
    }
    set_path(records[record], path, value)
    with pytest.raises(ValueError, match=error):
        sparse.compare(doc)


def test_self_frame_transform_must_be_identity():
    doc = sparse.fixture_document()
    frame = visit(doc, 8)
    frame["original_source_id"] = frame["registered_source_id"]
    frame["original_frame_id"] = frame["registered_frame_id"]
    frame["transform"].update(
        source_image_ids=[frame["registered_source_id"]],
        source_frame=frame["registered_frame_id"],
        matrix=[[1, 0, 1], [0, 1, 0], [0, 0, 1]],
    )
    with pytest.raises(ValueError, match="Nonidentity"):
        sparse.compare(doc)


def test_exact_image_frame_cannot_be_reused_for_another_day():
    doc = sparse.fixture_document()
    earlier, later = visit(doc, 8), visit(doc, 12)
    for key in ("original_source_id", "original_frame_id"):
        later[key] = earlier[key]
    for key in ("source_frame", "source_image_ids"):
        later["transform"][key] = earlier["transform"][key]
    with pytest.raises(ValueError, match="reused across different group or day"):
        sparse.compare(doc)


def test_reverse_competition_does_not_count_out_of_gate_source():
    doc = sparse.fixture_document()
    previous = visit(doc, 8)["detections"]
    visit(doc, 12)["detections"][0]["x_px"] = 40
    previous.append(
        {
            **previous[0],
            "detection_id": "outside",
            "neuron_candidate_id": "outside",
            "x_px": 29,
        }
    )
    result = sparse.compare(doc, max_distance_px=10, ambiguity_margin_px=10)
    assert row(result)["status"] == "PROPOSED"
    assert row(result, detection="outside")["status"] == "NO_CANDIDATE"


def test_ownership_and_reporter_score_rejected_without_opening_image_paths(tmp_path):
    doc = sparse.fixture_document()
    d = visit(doc, 8)["detections"][0]
    source_id = d["source_id"]
    source = next(s for s in doc["sources"] if s["id"] == source_id)
    source["path"] = str(tmp_path / "never-created.tiff")
    d["roi"] = {
        "id": "fixture-roi",
        "owner_neuron_candidate_id": d["neuron_candidate_id"],
        "source_id": source_id,
        "frame_id": d["frame_id"],
        "geometry_channel": "488",
        "sha256": "a" * 64,
    }
    assert row(sparse.compare(doc))["source_roi"] == d["roi"]
    d.update(score=1, score_kind="561 reporter")
    with pytest.raises(ValueError, match="(?i)score"):
        sparse.compare(doc)
    d.pop("score")
    d.pop("score_kind")
    d["roi"]["owner_neuron_candidate_id"] = "somebody-else"
    with pytest.raises(ValueError, match="ownership"):
        sparse.compare(doc)
    d["roi"]["owner_neuron_candidate_id"] = d["neuron_candidate_id"]
    later = visit(doc, 12)["detections"][0]
    later["roi"] = {**d["roi"], "source_id": later["source_id"], "sha256": "b" * 64}
    with pytest.raises(ValueError, match="reused ROI"):
        sparse.compare(doc)


@pytest.mark.parametrize("duplicate", ["source", "group", "visit", "detection", "case", "cap"])
def test_duplicate_and_bounded_populations(duplicate):
    doc = sparse.fixture_document()
    records = {
        "source": doc["sources"],
        "group": doc["groups"],
        "visit": scope(doc)["frames"],
        "detection": visit(doc, 8)["detections"],
        "case": doc["selection"]["case_ids"],
        "cap": visit(doc, 8)["detections"],
    }[duplicate]
    records.extend([copy.deepcopy(records[0])] * (501 if duplicate == "cap" else 1))
    with pytest.raises(ValueError):
        sparse.compare(doc)


@pytest.mark.parametrize("bad_json", ['{"x":1,"x":2}', '{"x":NaN}', '{"x":1e999}', "{", "[]"])
def test_invalid_json_rejected(tmp_path, bad_json):
    path = tmp_path / "bad.json"
    path.write_text(bad_json, encoding="utf-8")
    with pytest.raises(ValueError):
        sparse.load_bundle(path)


def test_input_lock_and_unsafe_receipts(tmp_path):
    path = receipt(tmp_path / "input.json", sparse.fixture_document())
    digest = checksum(path)
    assert sparse.load_bundle(path, expected_sha256=digest)["schema_version"] == sparse.SCHEMA
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        sparse.load_bundle(path, expected_sha256="0" * 64)
    link = tmp_path / "link.json"
    link.symlink_to(path)
    with pytest.raises(ValueError):
        sparse.load_bundle(link)
    with pytest.raises(ValueError):
        sparse.load_bundle(tmp_path / "missing.json")
    oversized = tmp_path / "oversized.json"
    with oversized.open("wb") as stream:
        stream.truncate(16 * 1024 * 1024 + 1)
    with pytest.raises(ValueError, match="bounded"):
        sparse.load_bundle(oversized)


def test_explicit_fixture_control_preserves_recorded_collision_and_disagreement():
    doc = sparse.fixture_document()
    report = sparse.compare(
        baseline(
            doc,
            control(doc),
            control(doc, "drift-gate"),
            control(doc, "crowded"),
            control(doc, "crowded", "d1"),
        )
    )
    assert report["baseline_availability"] == "FIXTURE_CONTROL_NOT_PRODUCTION"
    assert row(report)["agreement"] is True
    assert row(report, "drift-gate")["agreement"] is False
    assert row(report, "crowded")["agreement"] is None
    assert row(report, "ordinary", 12)["baseline_status"] == "UNAVAILABLE"
    assert report["counts"]["agreement_denominator"] == 2
    assert report["counts"]["disagreements"] == 1
    assert report["counts"]["baseline_many_to_one_targets"] == 1
    assert report["tracking_accuracy"] is None


@pytest.mark.parametrize("corruption", ["population", "endpoint", "duplicate", "skip", "method"])
def test_baseline_binds_population_and_exact_adjacent_endpoints(corruption):
    doc = sparse.fixture_document()
    baseline(doc, control(doc))
    recorded = doc["baseline"]
    if corruption == "population":
        visit(doc, 8)["detections"][0]["x_px"] += 1
    elif corruption == "endpoint":
        recorded["links"][0]["to_detection"] = "unknown"
    elif corruption == "duplicate":
        recorded["links"].append(copy.deepcopy(recorded["links"][0]))
    elif corruption == "skip":
        recorded["links"][0]["to_day"] = 16
    else:
        recorded["method"] = "RECORDED_PRODUCTION"
    with pytest.raises(ValueError):
        sparse.compare(doc)


def test_recorded_production_requires_current_frozen_hashes_without_executing_tracker():
    doc = sparse.fixture_document()
    doc["evidence_type"] = "AUTHENTIC_SOURCE_METADATA"
    for group in doc["groups"]:
        group["site_kind"] = "stored-selector"
    baseline(doc, control(doc))
    doc["baseline"]["method"] = "RECORDED_PRODUCTION"
    with pytest.raises(ValueError, match="current frozen baseline"):
        sparse.compare(doc)
    snapshot = sparse.baseline_snapshot()
    assert not snapshot["executed_here"]
    hashes = snapshot["file_sha256"]
    doc["baseline"].update(
        implementation_sha256=hashes["scripts/make_soma_anchored_bbox_movies_v2.py"],
        config_sha256=hashes["configs/unified_tmem_frozen.json"],
    )
    result = sparse.compare(doc)
    assert row(result)["agreement"] is True
    assert not result["scientific_inference_ready"]


def test_repeated_and_permuted_replay(tmp_path):
    doc = sparse.fixture_document()
    original = copy.deepcopy(doc)
    first_path = receipt(tmp_path / "one.json", doc)
    out1, out2, out3 = (tmp_path / f"result-{n}" for n in range(3))
    sparse.run(first_path, out1)
    sparse.run(first_path, out2)
    assert sparse.compare(doc) == sparse.compare(original)
    assert doc == original
    for field in ("sources", "groups"):
        doc[field].reverse()
    for group in doc["groups"]:
        group["frames"].reverse()
        for frame in group["frames"]:
            frame["detections"].reverse()
    other = receipt(tmp_path / "permuted.json", doc)
    sparse.run(other, out3)
    for filename in ("candidate_links.csv", "baseline_vs_comparator.csv", "comparison.md"):
        assert (out1 / filename).read_bytes() == (out2 / filename).read_bytes()
        assert (out1 / filename).read_bytes() == (out3 / filename).read_bytes()
    results = [json.loads((p / "benchmark_manifest.json").read_text()) for p in (out1, out2, out3)]
    assert results[0] == results[1]
    assert results[0].pop("input_sha256") != results[2].pop("input_sha256")
    assert results[0] == results[2]


def test_csv_escapes_spreadsheet_formulas_without_changing_raw_identifiers(tmp_path):
    doc = sparse.fixture_document()
    visit(doc, 8)["detections"][0]["detection_id"] = "=formula"
    output = tmp_path / "escaped"
    result = sparse.run(receipt(tmp_path / "receipt.json", doc), output)
    assert row(result, detection="=formula")["from_detection"] == "=formula"
    for filename in ("candidate_links.csv", "baseline_vs_comparator.csv"):
        with (output / filename).open(newline="", encoding="utf-8") as stream:
            assert any(link["from_detection"] == "'=formula" for link in csv.DictReader(stream))


def test_cli_private_exclusive_and_read_only(tmp_path):
    fixture, out = tmp_path / "fixture.json", tmp_path / "results"

    def cli(*args):
        return subprocess.run(
            [sys.executable, str(CLI), *map(str, args)], text=True, capture_output=True, check=False
        )

    assert cli("--make-fixture", fixture).returncode == 0
    assert stat.S_IMODE(fixture.stat().st_mode) == 0o600
    original = checksum(fixture)
    assert cli("--make-fixture", fixture).returncode == 2
    unsafe = tmp_path / "unsafe"
    unsafe.symlink_to(tmp_path, target_is_directory=True)
    assert cli("--input", fixture, "--out", unsafe / "child").returncode == 2
    assert cli("--input", fixture, "--out", fixture / "child").returncode == 2
    result = cli("--input", fixture, "--expected-input-sha256", original, "--out", out)
    assert result.returncode == 0, result.stderr
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    outputs = {p.name: checksum(p) for p in out.iterdir()}
    assert set(outputs) == {
        "benchmark_manifest.json",
        "candidate_links.csv",
        "baseline_vs_comparator.csv",
        "comparison.md",
        "tests_and_environment.txt",
    }
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in out.iterdir())
    with (out / "baseline_vs_comparator.csv").open(newline="", encoding="utf-8") as stream:
        links = list(csv.DictReader(stream))
    assert len(links) == 33 and {x["baseline_status"] for x in links} == {"UNAVAILABLE"}
    assert cli("--input", fixture, "--out", out).returncode == 2
    assert checksum(fixture) == original
    assert {p.name: checksum(p) for p in out.iterdir()} == outputs
