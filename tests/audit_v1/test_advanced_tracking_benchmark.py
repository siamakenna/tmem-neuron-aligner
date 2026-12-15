"""Synthetic controls for the locked advanced benchmark and its matching boundaries."""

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

from tmem_align.audit_v1 import advanced_tracking as advanced
from tmem_align.audit_v1 import advanced_tracking_benchmark as benchmark
from tmem_align.audit_v1 import longitudinal_diagnostics as legacy
from tmem_align.audit_v1 import sparse_tracking_benchmark as sparse

DAYS = (8, 12, 16, 20, 25, 29, 32, 36, 39)
CLI = Path(__file__).resolve().parents[2] / "scripts/run_advanced_tracking_benchmark.py"
SCOPE = ("Z99", "fixture:manual")
STABLE = {
    "benchmark_manifest.json",
    "association_outcomes.json",
    "METHOD_COMPARISON.csv",
    "MULTIWELL_SYNTHETIC_RESULTS.csv",
}


@pytest.fixture
def fixture():
    doc, truth = benchmark.generate("development")
    group = next(g for g in doc["groups"] if g["case_id"] == "ordinary")
    used = {
        frame[field]
        for frame in group["frames"]
        for field in ("original_source_id", "registered_source_id")
    }
    doc["groups"] = [group]
    doc["sources"] = [source for source in doc["sources"] if source["id"] in used]
    doc["selection"]["case_ids"] = ["ordinary"]
    for field in ("scenarios", "labels"):
        truth[field] = [
            row for row in truth[field] if row["site_or_scope"] == group["site_or_scope"]
        ]
    truth["population_sha256"] = sparse.population_digest(doc)
    return doc, truth


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def run(obs, truth, out, **locks):
    options = {
        "expected_input_sha256": sha(obs),
        "expected_truth_sha256": sha(truth),
        **locks,
    }
    return benchmark.run(obs, truth, out, **options)


def cli(*args):
    return subprocess.run(
        [sys.executable, str(CLI), *map(str, args)], capture_output=True, text=True, check=False
    )


def row_key(row):
    return tuple(row[k] for k in ("well", "site_or_scope", "from_day", "from_detection"))


def test_fixed_split_rosters_and_truth_are_disjoint_and_reproducible():
    seen = []
    for split in ("development", "heldout"):
        doc, truth = benchmark.generate(split)
        assert (doc, truth) == benchmark.generate(split)
        labels = benchmark.validate_truth(doc, truth)
        expected = {
            (g["well"], g["site_or_scope"], f["day"], d["detection_id"])
            for g in doc["groups"]
            for f in g["frames"]
            for d in f["detections"]
        }
        assert set(labels) == expected and None in labels.values()
        assert set(DAYS) == {f["day"] for g in doc["groups"] for f in g["frames"]}
        assert 8 <= len(doc["groups"]) <= 12
        sites_per_well = Counter(g["well"] for g in doc["groups"])
        assert len(sites_per_well) > 1 and max(sites_per_well.values()) >= 2
        scope_ids = {(g["well"], g["site_or_scope"]) for g in doc["groups"]}
        identities = {v for v in labels.values() if v is not None}
        assert len({key[-1] for key in labels}) == len(labels)
        seen.append(
            (
                set(sites_per_well),
                scope_ids,
                {key[-1] for key in labels},
                identities,
                {s["seed"] for s in truth["scenarios"]},
                {truth["seed"]},
            )
        )
        assert all(name not in json.dumps(doc) for name in sorted(identities)[:3])
    assert all(a.isdisjoint(b) for a, b in zip(*seen, strict=True))


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("wrong_split", "split does not match receipt"),
        ("population", "population mismatch"),
        ("missing_label", "Incomplete synthetic truth roster"),
        ("duplicate_key", "Invalid/duplicate synthetic truth key"),
        ("outside_roster", "Invalid/duplicate synthetic truth key"),
        ("same_visit_identity", "Duplicate identity in one synthetic visit"),
    ],
)
def test_truth_failure_is_detected_before_output(fixture, tmp_path, fault, reason):
    doc, truth = fixture
    first = truth["labels"][0]
    second = next(r for r in truth["labels"][1:] if r["day"] == first["day"])
    if fault == "wrong_split":
        truth.update(split="heldout", seed=benchmark.SEEDS["heldout"])
    elif fault == "population":
        truth["population_sha256"] = "0" * 64
    elif fault == "missing_label":
        truth["labels"].pop()
    elif fault == "duplicate_key":
        truth["labels"][-1] = dict(first)
    elif fault == "outside_roster":
        first["site_or_scope"] = "fixture:not-in-receipt"
    else:
        second["identity"] = first["identity"]
    out = tmp_path / "must-not-exist"
    with pytest.raises(ValueError, match=reason):
        run(write(tmp_path / "obs.json", doc), write(tmp_path / "truth.json", truth), out)
    assert not out.exists()


def test_truth_is_not_a_matching_argument_and_cannot_change_predictions(
    fixture, tmp_path, monkeypatch
):
    doc, truth = fixture
    obs = write(tmp_path / "obs.json", doc)
    original = advanced.evaluate
    inputs = []

    def capture(document, *, timings):
        inputs.append(copy.deepcopy(document))
        return original(document, timings=timings)

    monkeypatch.setattr(advanced, "evaluate", capture)
    first, second = tmp_path / "first", tmp_path / "second"
    run(obs, write(tmp_path / "first.json", truth), first)
    day = truth["labels"][0]["day"]
    a, b = [r for r in truth["labels"] if r["day"] == day][:2]
    a["identity"], b["identity"] = b["identity"], a["identity"]
    run(obs, write(tmp_path / "second.json", truth), second)
    assert inputs == [doc, doc]
    assert (first / "association_outcomes.json").read_bytes() == (
        second / "association_outcomes.json"
    ).read_bytes()
    assert (first / "METHOD_COMPARISON.csv").read_bytes() != (
        second / "METHOD_COMPARISON.csv"
    ).read_bytes()


def test_unchanged_baselines_and_no_graph_bridges_or_cross_site_edges():
    doc = legacy.fixture_document()
    original = copy.deepcopy(doc)
    old = legacy.evaluate(doc)
    new = advanced.evaluate(doc)
    assert doc == original
    assert new["production"] == new["authentic_comparison"] == "NOT_EVALUATED"
    assert new["population_sha256"] == sparse.population_digest(doc)
    assert len(new["links"]) == len(old["links"])
    old_rows = {row_key(row): row for row in old["links"]}
    frames = {
        (g["well"], g["site_or_scope"], f["day"]): f for g in doc["groups"] for f in g["frames"]
    }
    for row in new["links"]:
        key = row_key(row)
        arms = row["arms"]
        assert {m: arms[m] for m in ("B", "C")} == {m: old_rows[key]["arms"][m] for m in ("B", "C")}
        assert (row["from_day"], row["to_day"]) in set(pairwise(DAYS))
        for method in new["methods"]:
            a = arms[method]
            if not row["shared_qc"]:
                assert a["status"] == "BLOCKED" and a["target"] is None
            if a["status"] == "PROPOSED":
                target_frame = frames[(*key[:2], row["to_day"])]
                assert target_frame["registration_qc"] == "pass"
                assert a["target"] in {
                    d["detection_id"] for d in target_frame["detections"] if d["qc"] == "pass"
                }
            if method == "U" and a["status"] == "PROPOSED":
                assert a["target"] == arms["C_PLUS"]["target"]
    for method in new["methods"]:
        graph = new["graph"][method]
        assert graph["accepted_independent_links"] is graph["biological_reappearance"] is None
        nodes = [tuple(n) for f in graph["fragments"] for n in f]
        assert len(nodes) == len(set(nodes)) == graph["nodes_with_eligible_observation"]
        for fragment in graph["fragments"]:
            assert all(
                a[:2] == b[:2] and (a[2], b[2]) in set(pairwise(DAYS))
                for a, b in pairwise(fragment)
            )


def test_constellation_recovers_proper_rotation_and_translation_with_distinct_neighbors():
    points = dict(zip("abcdef", [0j, 17 + 3j, 34 + 28j, 4 + 47j, 51 + 7j, 22 + 55j], strict=True))
    other = {"other-" + k: (0.8 + 0.6j) * z + 150 + 125j for k, z in points.items()}
    for matcher, right in [
        (advanced.constellation, other),
        (advanced.neighborhood, {"other-" + k: z + 2 + 3j for k, z in points.items()}),
    ]:
        results = matcher(points, right)
        assert len(results) == len(points)
        assert all(
            row["status"] == "PROPOSED" and row["target"] == "other-" + key
            for key, row in results.items()
        )
    assert all(
        row["inliers"] == len(points) for row in advanced.constellation(points, other).values()
    )


@pytest.mark.parametrize("matcher", [advanced.neighborhood, advanced.constellation])
def test_insufficient_geometry_and_compute_cap_abstain(matcher):
    small = {"a": 0j, "b": 10 + 2j}
    rows = matcher(small, {"c": 1j, "d": 10 + 3j})
    assert all(row["status"] == "ABSTAINED" and row["target"] is None for row in rows.values())
    large = {str(i): complex(i, i) for i in range(advanced.OPTIONS["max_detections"] + 1)}
    rows = matcher(large, small)
    assert set(rows) == set(large)
    assert {row["reason"] for row in rows.values()} == {"COMPUTE_CAP"}
    assert all(row["status"] == "NOT_EVALUATED" and row["target"] is None for row in rows.values())


def test_rotationally_symmetric_constellation_never_uses_name_to_break_tie():
    square = {"a": 0j, "b": 17 + 0j, "c": 17 + 17j, "d": 17j}
    target = {str(i): z + 40 + 10j for i, z in enumerate(square.values())}
    for outcomes in (
        advanced.constellation(square, target),
        advanced.constellation(target, square),
    ):
        assert all(r["status"] == "ABSTAINED" and r["target"] is None for r in outcomes.values())


@pytest.mark.parametrize("skip_support", [0, 3, 4])
def test_three_visit_veto_needs_supported_contradiction_and_cannot_add_edge(skip_support):
    def row(day, next_day, detection, target):
        return {
            "well": SCOPE[0],
            "site_or_scope": SCOPE[1],
            "from_day": day,
            "to_day": next_day,
            "from_detection": detection,
            "arms": {"C_PLUS_NO_TEMPORAL": {"status": "PROPOSED", "target": target}},
        }

    rows = [row(8, 12, "a", "b"), row(12, 16, "b", "c")]
    original = copy.deepcopy(rows)
    skip = (
        {(*SCOPE, 8, "a"): {"status": "PROPOSED", "target": "different", "inliers": skip_support}}
        if skip_support
        else {}
    )
    advanced.temporal_veto(rows, skip)
    assert [r["arms"]["C_PLUS_NO_TEMPORAL"] for r in rows] == [
        r["arms"]["C_PLUS_NO_TEMPORAL"] for r in original
    ]
    first = rows[0]["arms"]["C_PLUS"]
    assert rows[1]["arms"]["C_PLUS"]["target"] == "c"
    if skip_support >= 4:
        assert first["status"] == "ABSTAINED" and first["target"] is None
        assert first["withheld_target"] == "b"
        assert first["reason"] == "CONTRADICTORY_THREE_VISIT_EVIDENCE"
    else:
        assert first == original[0]["arms"]["C_PLUS_NO_TEMPORAL"]


def test_graph_rejects_injected_many_to_one_proposals(monkeypatch, fixture):
    def collide(left, right):
        target = next(iter(right), None)
        return {
            key: {"status": "PROPOSED", "reason": "TEST_COMPETITION", "target": target}
            for key in left
        }

    monkeypatch.setattr(advanced, "constellation", collide)
    report = advanced.evaluate(fixture[0])
    rows = [r["arms"]["D"] for r in report["links"] if r["from_day"] == 8]
    assert len(rows) > 1
    assert {r["graph_status"] for r in rows} == {"UNRESOLVED_TARGET_COLLISION"}
    assert report["graph"]["D"]["hypothesis_edges"] == 0
    assert report["graph"]["D"]["collision_targets"] == len(DAYS) - 1


def test_scoring_separates_qc_truth_distractors_collisions_and_correct_fragments():
    bdays = {8, 12, 16, 25, 29}
    lookup = {}
    frames = []
    for day in DAYS:
        identities = ["A"] + (["B"] if day in bdays else []) + (["C"] if day == 16 else [])
        if day in (12, 25):
            identities.append(None)
        labels = [(f"{day}:{i}", identity) for i, identity in enumerate(identities)]
        lookup.update({(*SCOPE, day, key): identity for key, identity in labels})
        frames.append(
            {
                "day": day,
                "status": "observed",
                "registration_qc": "pass",
                "detections": [{"detection_id": key, "qc": "pass"} for key, _ in labels],
            }
        )
    rows = []
    for day, nxt in pairwise(DAYS):
        for (_, _, d, key), identity in lookup.items():
            if d != day:
                continue
            outcome = {"status": "NO_CANDIDATE", "target": None}
            if identity == "A":
                outcome.update(status="PROPOSED", target=f"{nxt}:0", graph_status="HYPOTHESIS_EDGE")
            if (identity, day) in {("B", 8), ("B", 12)}:
                outcome.update(status="PROPOSED", target=f"{nxt}:2", graph_status="HYPOTHESIS_EDGE")
            if day == 25 and identity in ("B", None):
                outcome.update(
                    status="PROPOSED", target="29:1", graph_status="UNRESOLVED_TARGET_COLLISION"
                )
            outcome["reason"] = "HAND_CHECK"
            rows.append(
                {
                    "well": SCOPE[0],
                    "site_or_scope": SCOPE[1],
                    "from_day": day,
                    "to_day": nxt,
                    "from_detection": key,
                    "shared_qc": True,
                    "arms": {"D": outcome},
                }
            )
    scope = dict(zip(("well", "site_or_scope"), SCOPE, strict=True))
    predictions = {
        "methods": ["D"],
        "visits": [
            dict(
                scope, day=f["day"], registration_qc="pass", passing_detections=len(f["detections"])
            )
            for f in frames
        ],
        "groups": [dict(scope, frames=frames)],
        "links": rows,
    }
    totals, breakdown, failures, _ = benchmark.score(
        predictions, lookup, [dict(scope, difficulty="manual", missing_visit_count=0)]
    )
    result = totals["D"]
    expected = {
        "eligible_anchors": 16,
        "true_opportunities": 11,
        "proposed": 12,
        "correct": 9,
        "incorrect": 3,
        "missed": 2,
        "graph_edges": 10,
        "graph_collisions": 2,
        "identity_switches": 1,
        "truth_trajectories": 3,
        "unavoidable_breaks": 1,
        "gap_return_opportunities": 1,
        "gap_return_links": 0,
        "added_breaks": 3,
        "correct_fragments": 7,
        "eligible_complete_tracks": 1,
        "correct_complete_tracks": 1,
    }
    assert {key: result[key] for key in expected} == expected
    assert result["precision"] == 9 / 12 and result["recall"] == 9 / 11
    assert result["coverage"] == 12 / 16 and result["complete_track_recall"] == 1
    assert Counter(r["class"] for r in failures) == {"DISTRACTOR": 2, "WRONG_IDENTITY": 1}
    assert breakdown[-1]["row_level"] == "site_trajectory" and breakdown[-1]["precision"] is None


@pytest.mark.parametrize("fault", ["alias", "site", "inverted", "no_transform", "reporter"])
def test_invalid_provenance_is_not_scored_or_allocated(fixture, tmp_path, fault):
    doc, truth = fixture
    first, second = doc["groups"][0]["frames"][:2]
    d = first["detections"][0]
    if fault == "alias":
        a = next(s for s in doc["sources"] if s["id"] == first["registered_source_id"])
        b = next(s for s in doc["sources"] if s["id"] == second["registered_source_id"])
        a.update(container_id="test-stack", selector="T0:C488:S0:Z0")
        b.update(container_id=a["container_id"], selector=a["selector"], sha256=a["sha256"])
    elif fault == "site":
        d["source_id"] = "fixture:other-site:registered"
    elif fault == "inverted":
        t = first["transform"]
        t["source_frame"], t["destination_frame"] = t["destination_frame"], t["source_frame"]
        t["source_image_ids"], t["destination_image_ids"] = (
            t["destination_image_ids"],
            t["source_image_ids"],
        )
    elif fault == "no_transform":
        del first["transform"]
    else:
        d.update(score=1, score_kind="561 reporter")
    out = tmp_path / "no-output"
    with pytest.raises(ValueError):
        run(write(tmp_path / "obs.json", doc), write(tmp_path / "truth.json", truth), out)
    assert not out.exists()


@pytest.mark.parametrize(
    "fault",
    [
        "observation_lock",
        "truth_lock",
        "authentic",
        "duplicate",
        "nonfinite",
        "symlink",
        "nonregular",
    ],
)
def test_input_guards_fail_closed(fixture, tmp_path, fault):
    doc, truth = fixture
    obs = write(tmp_path / "obs.json", doc)
    labels = write(tmp_path / "truth.json", truth)
    locks = {}
    if fault == "authentic":
        doc["evidence_type"] = "AUTHENTIC_SOURCE_METADATA"
        write(obs, doc)
    elif fault == "duplicate":
        obs.write_text('{"evidence_type":"AUTHENTIC_SOURCE_METADATA",' + obs.read_text()[1:])
    elif fault == "nonfinite":
        doc["groups"][0]["frames"][0]["detections"][0]["x_px"] = float("nan")
        write(obs, doc)
    elif fault == "symlink":
        alias = tmp_path / "alias.json"
        alias.symlink_to(obs)
        obs = alias
    elif fault == "nonregular":
        obs = tmp_path / "directory.json"
        obs.mkdir()
        locks["expected_input_sha256"] = "a" * 64
    elif fault == "observation_lock":
        locks["expected_input_sha256"] = "a" * 64
    else:
        locks["expected_truth_sha256"] = "a" * 64
    out = tmp_path / "no-output"
    with pytest.raises((ValueError, OSError)):
        if fault == "nonregular":
            benchmark.run(obs, labels, out, expected_truth_sha256=sha(labels), **locks)
        else:
            run(obs, labels, out, **locks)
    assert not out.exists()


def test_cli_digest_locked_replay_is_private_stable_and_does_not_overwrite(fixture, tmp_path):
    doc, truth = fixture
    nonexistent_image = tmp_path / "no-pixels.tiff"
    doc["sources"][0]["path"] = str(nonexistent_image)
    truth["population_sha256"] = sparse.population_digest(doc)
    obs = write(tmp_path / "obs.json", doc)
    labels = write(tmp_path / "truth.json", truth)
    first, second, incomplete = (tmp_path / name for name in ("first", "second", "incomplete"))
    args = (
        "--input",
        obs,
        "--truth",
        labels,
        "--expected-input-sha256",
        sha(obs),
        "--expected-truth-sha256",
        sha(labels),
    )
    result = cli(*args, "--out", first)
    assert result.returncode == 0, result.stderr
    assert "Authentic comparison NOT_EVALUATED" in result.stdout
    manifest = run(obs, labels, second)
    assert manifest["observation_sha256"] == sha(obs) and manifest["truth_sha256"] == sha(labels)
    assert manifest["frozen_production"] == manifest["authentic_comparison"] == "NOT_EVALUATED"
    assert {p.name for p in first.iterdir()} == STABLE | {"telemetry.json"}
    assert stat.S_IMODE(first.stat().st_mode) == 0o700
    for p in first.iterdir():
        assert stat.S_IMODE(p.stat().st_mode) == 0o600
        if p.name in STABLE:
            assert p.read_bytes() == (second / p.name).read_bytes()
    for name, digest in manifest["deterministic_artifact_sha256"].items():
        assert digest == sha(first / name)
    assert "method_or_phase_seconds" not in manifest
    assert "method_or_phase_seconds" in json.loads((first / "telemetry.json").read_text())
    rows = list(csv.DictReader((first / "MULTIWELL_SYNTHETIC_RESULTS.csv").open(newline="")))
    for method in advanced.METHODS:
        pairs = [
            (int(r["from_day"]), int(r["to_day"]))
            for r in rows
            if r["method"] == method and r["row_level"] == "transition"
        ]
        assert pairs == list(pairwise(DAYS))
    receipt = first / "benchmark_manifest.json"
    before = sha(receipt)
    incomplete.mkdir()
    for out in (first, incomplete):
        failed = cli(*args, "--out", out)
        assert failed.returncode == 2 and "BENCHMARK_BLOCKED" in failed.stderr
    assert not list(incomplete.iterdir()) and sha(receipt) == before
    assert not nonexistent_image.exists()
    generated = tmp_path / "generated"
    result = cli("--generate", "development", "--out", generated)
    assert result.returncode == 0, result.stderr
    assert {p.name for p in generated.iterdir()} == {"observations.json", "truth.json"}
    assert json.loads((generated / "truth.json").read_text())["split"] == "development"
