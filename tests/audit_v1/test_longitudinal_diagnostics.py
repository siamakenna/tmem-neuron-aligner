"""Adversarial longitudinal diagnostic controls using only synthetic metadata."""

import copy
import csv
import hashlib
import json
import stat
import subprocess
import sys
from collections import Counter
from itertools import pairwise
from pathlib import Path

import pytest

from tmem_align.audit_v1 import longitudinal_diagnostics as longitudinal
from tmem_align.audit_v1 import sparse_tracking_benchmark as sparse

DAYS = (8, 12, 16, 20, 25, 29, 32, 36, 39)
REPO = Path(__file__).resolve().parents[2]
CLI = REPO / "scripts" / "run_longitudinal_diagnostics.py"


def group(doc, case):
    return next(g for g in doc["groups"] if g["case_id"] == case)


def frame(doc, case, day):
    return next(f for f in group(doc, case)["frames"] if f["day"] == day)


def source(doc, visit, role):
    key = visit[f"{role}_source_id"], visit[f"{role}_frame_id"]
    return next(s for s in doc["sources"] if (s["id"], s["frame_id"]) == key)


def anchor_key(row):
    return tuple(row[k] for k in ("well", "site_or_scope", "from_day", "from_detection"))


def outcome(report, case, day, detection, arm="C"):
    return next(
        r["arms"][arm]
        for r in report["links"]
        if (r["case_id"], r["from_day"], r["from_detection"]) == (case, day, detection)
    )


def points(doc, day, coords, names=None):
    f = frame(doc, "neighborhood", day)
    template = f["detections"][0]
    if names is None:
        names = [f"p{idx}" for idx in range(len(coords))]
    f["detections"] = [
        dict(template, detection_id=name, neuron_candidate_id=name, x_px=x, y_px=y)
        for name, (x, y) in zip(names, coords, strict=True)
    ]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(tmp_path, doc, label):
    path = tmp_path / f"{label}.json"
    path.write_text(json.dumps(doc, allow_nan=False), encoding="utf-8")
    out = tmp_path / label
    return longitudinal.run(path, out, expected_sha256=digest(path)), out


def cli(*args):
    return subprocess.run(
        [sys.executable, str(CLI), *map(str, args)], capture_output=True, text=True, check=False
    )


def test_scheduled_coverage_shared_sparse_parity_and_nonadopted_graph():
    doc = longitudinal.fixture_document()
    before = copy.deepcopy(doc)
    report = longitudinal.evaluate(doc)
    assert doc == before
    counts = report["counts"]
    assert (counts["wells"], counts["groups"], counts["scheduled_visits"]) == (4, 5, 45)
    assert counts["eligible_visit_pairs"] == 34
    assert counts["anchor_rows"] == 73
    assert tuple(report["expected_days"]) == DAYS
    assert counts["visit_disposition"] == {
        "MISSING": 1,
        "UNRECORDED": 1,
        "OBSERVED_EMPTY": 1,
        "REGISTRATION_QC_BLOCKED": 2,
        "OBSERVED_WITH_ELIGIBLE_DETECTIONS": 40,
    }
    coverage = {}
    for pair in report["pair_coverage"]:
        key = pair["well"], pair["site_or_scope"]
        coverage.setdefault(key, []).append((pair["from_day"], pair["to_day"]))
    assert len(coverage) == 5
    assert any(n > 1 for n in Counter(well for well, _ in coverage).values())
    assert all(pairs == list(pairwise(DAYS)) for pairs in coverage.values())
    b = sparse.compare(doc, max_distance_px=60, ambiguity_margin_px=10)
    assert b["pair_coverage"] == report["pair_coverage"]
    links = {anchor_key(r): r for r in report["links"]}
    assert set(links) == {anchor_key(r) for r in b["links"]}
    for link in b["links"]:
        row = links[anchor_key(link)]
        assert row["to_day"] == link["to_day"]
        assert row["arms"]["B"]["status"] == link["status"]
        assert row["arms"]["B"]["reason"] == link["reason"]
        assert row["arms"]["B"]["target"] == link["proposed_to_detection"]
        if link["status"] == "BLOCKED":
            assert row["arms"]["C"]["status"] == "BLOCKED"
            assert row["arms"]["C"]["reason"] == link["reason"]
    assert report["methods"]["A"]["availability"] == "UNAVAILABLE"
    assert not report["methods"]["A"]["production_executed_here"]
    assert report["authentic_comparison"] == "BLOCKED"
    assert not report["scientific_inference_ready"] and not report["adopted"]
    assert all(
        report[key] is None
        for key in (
            "precision",
            "recall",
            "tracking_accuracy",
            "identity_switches",
            "biological_loss",
        )
    )
    assert counts["agreement_not_accuracy"]["A_vs_B"] == {
        "denominator": 0,
        "agreements": None,
        "disagreements": None,
    }
    assert counts["agreement_not_accuracy"]["B_vs_C"] == {
        "denominator": 48,
        "agreements": 48,
        "disagreements": 0,
    }
    for method in "ABC":
        graph = report["graph"][method]
        assert graph["accepted_independent_links"] is graph["biological_reappearance"] is None
        nodes = [tuple(node) for fragment in graph["fragments"] for node in fragment]
        assert len(nodes) == len(set(nodes))
        for fragment in graph["fragments"]:
            for start, end in pairwise(fragment):
                assert start[:2] == end[:2]
                assert (start[2], end[2]) in set(pairwise(DAYS))
    assert report["graph"]["C"]["full_nine_visit_hypotheses"] == 5
    assert any(f[0][-1] != f[1][-1] for f in report["graph"]["C"]["fragments"] if len(f) == 9)
    assert all(
        len(fragment) <= 1
        for fragment in report["graph"]["C"]["fragments"]
        if fragment[0][1] == group(doc, "failed-missing")["site_or_scope"]
    )


def test_arm_c_distinguishes_support_no_target_and_registration_qc():
    doc = longitudinal.fixture_document()
    report = longitudinal.evaluate(doc)
    supported = outcome(report, "neighborhood", 8, "d0-0")
    assert supported["status"] == "PROPOSED" and supported["target"] == "d1-0"
    assert supported["alternatives"][0]["support"] >= 2
    assert supported["alternatives"][0]["mean_residual_px"] == 0
    assert supported["candidate_count"] > len(supported["alternatives"]) == 4
    assert outcome(report, "ordinary", 8, "d0")["reason"] == "INSUFFICIENT_NEIGHBORHOOD_SUPPORT"
    assert outcome(report, "drift-gate", 8, "d0")["status"] == "NO_CANDIDATE"
    assert outcome(report, "failed-missing", 12, "d0")["reason"] == "MISSING_DESTINATION_VISIT"
    assert outcome(report, "failed-missing", 20, "d0")["reason"] == "REGISTRATION_QC_BLOCKED"
    assert any(
        v["day"] == 20 and v["case_id"] == "failed-missing" and v["registration_qc"] == "unclear"
        for v in report["visits"]
    )


@pytest.mark.parametrize(
    ("duplicate_day", "reason"),
    [(8, "REVERSE_NEIGHBORHOOD_COMPETITION"), (12, "AMBIGUOUS_NEIGHBORHOOD_DESTINATION")],
)
def test_arm_c_never_resolves_equally_supported_competition_by_identifier(duplicate_day, reason):
    doc = longitudinal.fixture_document()
    base = [(100, 100), (117, 97), (103, 123)]
    duplicate = [*base, base[0]]
    points(doc, 8, duplicate if duplicate_day == 8 else base)
    points(doc, 12, duplicate if duplicate_day == 12 else base)
    first = outcome(longitudinal.evaluate(doc), "neighborhood", 8, "p0")
    assert (first["status"], first["reason"], first["target"]) == ("ABSTAINED", reason, None)
    names = ["p0", "p1", "p2", "a-sorts-before-p0"]
    points(doc, duplicate_day, duplicate, names)
    frame(doc, "neighborhood", duplicate_day)["detections"].reverse()
    second = outcome(longitudinal.evaluate(doc), "neighborhood", 8, "p0")
    assert (second["status"], second["reason"], second["target"]) == ("ABSTAINED", reason, None)


def test_arm_c_cutoff_tie_is_not_resolved_by_sorting_and_budget_does_not_thin():
    doc = longitudinal.fixture_document()
    points(doc, 8, [(100, 100), (105, 100), (95, 100), (100, 105), (100, 95), (103, 104)])
    tied = outcome(longitudinal.evaluate(doc), "neighborhood", 8, "p0")
    assert tied["status"] == "ABSTAINED"
    assert {a["reason"] for a in tied["alternatives"]} == {"NEIGHBOR_CUTOFF_TIE"}
    points(doc, 8, [(100 + i % 16, 100 + i // 16) for i in range(129)])
    report = longitudinal.evaluate(doc)
    anchors = [
        row for row in report["links"] if row["case_id"] == "neighborhood" and row["from_day"] == 8
    ]
    assert len(anchors) == 129
    for row in anchors:
        c = row["arms"]["C"]
        assert (c["status"], c["reason"], c["candidate_count"]) == (
            "NOT_EVALUATED",
            "C_PAIR_COMPUTE_BUDGET",
            None,
        )
        assert not c["comparable"] and c["target"] is None


def test_fixture_control_collisions_are_not_production_or_hypothesis_edges():
    doc = longitudinal.fixture_document()
    scope = group(doc, "crowded")
    doc["baseline"] = {
        "method": "FIXTURE_CONTROL_NOT_PRODUCTION",
        "implementation_sha256": "a" * 64,
        "config_sha256": "b" * 64,
        "population_sha256": sparse.population_digest(doc),
        "links": [
            {
                "well": scope["well"],
                "site_or_scope": scope["site_or_scope"],
                "from_day": 8,
                "to_day": 12,
                "from_detection": detection,
                "to_detection": "d0",
                "status": "PROPOSED",
                "score": 0.8,
                "flags": ["FIXTURE"],
            }
            for detection in ("d0", "d1")
        ],
    }
    report = longitudinal.evaluate(doc)
    assert report["methods"]["A"]["availability"] == "FIXTURE_CONTROL_NOT_PRODUCTION"
    assert not report["methods"]["A"]["production_executed_here"]
    graph = report["graph"]["A"]
    assert (graph["proposed_edges"], graph["collision_edges"], graph["collision_targets"]) == (
        2,
        2,
        1,
    )
    assert graph["hypothesis_edges"] == 0
    for detection in ("d0", "d1"):
        a = outcome(report, "crowded", 8, detection, "A")
        assert a["status"] == "PROPOSED" and a["target"] == "d0"
        assert a["graph_status"] == "UNRESOLVED_TARGET_COLLISION"


@pytest.mark.parametrize(
    ("defect", "error"),
    [
        ("alias", "Indexed observation reused"),
        ("wrong_frame", "source/frame/channel"),
        ("self_transform", "Nonidentity"),
        ("candidate", "duplicate detection/candidate"),
        ("roi", "ownership"),
        ("reporter_key", "Reporter-derived"),
        ("reporter_score", "(?i)score"),
        ("reporter_channel", "source/frame/channel"),
    ],
)
def test_shared_validator_rejects_provenance_and_reporter_conflicts_before_output(
    tmp_path, defect, error
):
    doc = longitudinal.fixture_document()
    f = frame(doc, "neighborhood", 8)
    d = f["detections"][0]
    if defect == "alias":
        a = source(doc, f, "registered")
        b = source(doc, frame(doc, "neighborhood", 12), "registered")
        a.update(container_id="fixture-stack", selector="T=0;C=488")
        b.update(container_id=a["container_id"], selector=a["selector"], sha256=a["sha256"])
    elif defect == "wrong_frame":
        d["frame_id"] = group(doc, "ordinary")["coordinate_frame"]
    elif defect == "self_transform":
        source(doc, f, "original")["frame_id"] = f["registered_frame_id"]
        f["original_frame_id"] = f["registered_frame_id"]
        f["transform"]["source_frame"] = f["registered_frame_id"]
        f["transform"]["matrix"] = [[1, 0, 1], [0, 1, 0], [0, 0, 1]]
    elif defect == "candidate":
        f["detections"][1]["neuron_candidate_id"] = d["neuron_candidate_id"]
    elif defect == "roi":
        d["roi"] = {
            "id": "fixture-roi",
            "owner_neuron_candidate_id": "wrong-neuron",
            "source_id": d["source_id"],
            "frame_id": d["frame_id"],
            "geometry_channel": "488",
            "sha256": "a" * 64,
        }
    elif defect == "reporter_key":
        d["phenotype_intensity"] = 80
    elif defect == "reporter_score":
        d.update(score=1, score_kind="561 reporter")
    else:
        source(doc, f, "registered")["channel"] = "561"
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    out = tmp_path / "forbidden"
    with pytest.raises(ValueError, match=error):
        longitudinal.run(path, out, expected_sha256=digest(path))
    assert not out.exists()


def test_valid_source_path_is_opaque_and_structural_scores_cannot_change_links(tmp_path):
    doc = longitudinal.fixture_document()
    before = longitudinal.evaluate(doc)
    for s in doc["sources"]:
        s["path"] = str(tmp_path / "not-a-real-image.tif")
    for f in group(doc, "neighborhood")["frames"]:
        for n, detection in enumerate(f["detections"]):
            detection.update(score=float(n * 10_000), score_kind="488 structural QC")
    after, _ = run(tmp_path, doc, "scored")
    assert after["links"] == before["links"]
    assert after["graph"] == before["graph"]
    assert not (tmp_path / "not-a-real-image.tif").exists()


def test_even_schema_valid_authentic_metadata_is_blocked(tmp_path):
    doc = longitudinal.fixture_document()
    doc["evidence_type"] = "AUTHENTIC_SOURCE_METADATA"
    for g in doc["groups"]:
        g["site_kind"] = "stored-selector"
    assert sparse.validate_bundle(doc)["evidence_type"] == "AUTHENTIC_SOURCE_METADATA"
    with pytest.raises(ValueError, match="Authentic execution blocked"):
        longitudinal.evaluate(doc)
    path = tmp_path / "authentic-label-control.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    out = tmp_path / "blocked"
    result = cli("--input", path, "--expected-input-sha256", digest(path), "--out", out)
    assert result.returncode == 2 and "Authentic execution blocked" in result.stderr
    assert not out.exists()


@pytest.mark.parametrize("bad", [b'{"a":NaN}', b'{"a":1,"a":2}', b'{"a":"\xff"}'])
def test_malformed_input_refuses_output(tmp_path, bad):
    path = tmp_path / "malformed.json"
    path.write_bytes(bad)
    out = tmp_path / "blocked"
    result = cli("--input", path, "--expected-input-sha256", digest(path), "--out", out)
    assert result.returncode == 2
    assert not out.exists()


def test_manifest_and_outputs_replay_with_only_raw_digest_changing(tmp_path):
    doc = longitudinal.fixture_document()
    first, out1 = run(tmp_path, doc, "one")
    second, out2 = run(tmp_path, doc, "two")
    assert first == second
    doc["sources"].reverse()
    doc["groups"].reverse()
    doc["selection"]["case_ids"].reverse()
    for g in doc["groups"]:
        g["frames"].reverse()
        for f in g["frames"]:
            f["detections"].reverse()
    third, out3 = run(tmp_path, doc, "three")
    names = ("visit_coverage.csv", "association_outcomes.csv", "summary.html")
    for name in names:
        assert (
            (out1 / name).read_bytes() == (out2 / name).read_bytes() == (out3 / name).read_bytes()
        )
    manifests = [
        json.loads((out / "longitudinal_manifest.json").read_bytes()) for out in (out1, out2, out3)
    ]
    assert manifests == [first, second, third]
    assert first["input_sha256"] == second["input_sha256"] != third["input_sha256"]
    assert first["population_sha256"] == third["population_sha256"] == sparse.population_digest(doc)
    assert {k: v for k, v in first.items() if k != "input_sha256"} == {
        k: v for k, v in third.items() if k != "input_sha256"
    }
    expected_files = {
        "longitudinal_diagnostics": Path(longitudinal.__file__),
        "sparse_tracking_benchmark": Path(sparse.__file__),
    }
    assert first["implementation_sha256"] == {k: digest(path) for k, path in expected_files.items()}
    hashes = first["frozen_source_snapshot"]["file_sha256"]
    for name in (
        "configs/unified_tmem_frozen.json",
        "scripts/make_soma_anchored_bbox_movies_v2.py",
    ):
        assert hashes[name] == digest(REPO / name)
    assert not first["frozen_source_snapshot"]["executed_here"]


def test_manifest_bytes_are_stable_under_recursive_object_key_reversal(tmp_path):
    def reverse_keys(value):
        if isinstance(value, dict):
            return {key: reverse_keys(value[key]) for key in reversed(value)}
        if isinstance(value, list):
            return [reverse_keys(item) for item in value]
        return value

    doc = longitudinal.fixture_document()
    first, original = run(tmp_path, doc, "original-key-order")
    second, reordered = run(tmp_path, reverse_keys(doc), "reversed-key-order")
    assert first["input_sha256"] != second["input_sha256"]
    assert first["population_sha256"] == second["population_sha256"]
    for filename in ("visit_coverage.csv", "association_outcomes.csv", "summary.html"):
        assert (original / filename).read_bytes() == (reordered / filename).read_bytes()

    def mask_raw_digest(directory, result):
        raw = (directory / "longitudinal_manifest.json").read_bytes()
        field = f'"input_sha256": "{result["input_sha256"]}"'.encode()
        assert raw.count(field) == 1
        return raw.replace(field, b'"input_sha256": "<raw-input-digest>"', 1)

    assert mask_raw_digest(original, first) == mask_raw_digest(reordered, second)


def test_cli_locks_inputs_protects_outputs_and_escapes_csv_html(tmp_path):
    fixture = tmp_path / "fixture.json"
    assert cli("--make-fixture", fixture).returncode == 0
    assert stat.S_IMODE(fixture.stat().st_mode) == 0o600
    assert cli("--make-fixture", fixture).returncode == 2
    doc = json.loads(fixture.read_bytes())
    frame(doc, "ordinary", 8)["detections"][0]["detection_id"] = "=formula"
    group(doc, "ordinary")["difficulty"] = "<script>local-only</script>"
    fixture.write_text(json.dumps(doc), encoding="utf-8")
    checksum = digest(fixture)
    result = tmp_path / "result"
    assert cli("--input", fixture, "--out", result).returncode == 2
    assert (
        cli("--input", fixture, "--expected-input-sha256", "a" * 64, "--out", result).returncode
        == 2
    )
    assert not result.exists()
    alias = tmp_path / "alias.json"
    alias.symlink_to(fixture)
    assert (
        cli("--input", alias, "--expected-input-sha256", checksum, "--out", result).returncode == 2
    )
    assert (
        cli(
            "--input", fixture, "--expected-input-sha256", checksum, "--out", fixture / "nested"
        ).returncode
        == 2
    )
    output = cli("--input", fixture, "--expected-input-sha256", checksum, "--out", result)
    assert output.returncode == 0, output.stderr
    assert stat.S_IMODE(result.stat().st_mode) == 0o700
    before = {p.name: digest(p) for p in result.iterdir()}
    assert set(before) == {
        "longitudinal_manifest.json",
        "visit_coverage.csv",
        "association_outcomes.csv",
        "summary.html",
    }
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in result.iterdir())
    assert (
        cli("--input", fixture, "--expected-input-sha256", checksum, "--out", result).returncode
        == 2
    )
    assert {p.name: digest(p) for p in result.iterdir()} == before
    assert digest(fixture) == checksum
    with (result / "association_outcomes.csv").open(newline="", encoding="utf-8") as stream:
        assert any(row["from_detection"] == "'=formula" for row in csv.DictReader(stream))
    html = (result / "summary.html").read_text(encoding="utf-8")
    assert "&lt;script&gt;local-only&lt;/script&gt;" in html and "<script>" not in html
