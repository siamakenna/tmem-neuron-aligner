"""Phase 6 tracking tests with generated metadata only; no held-out scoring."""

import copy
import hashlib
import json
import stat
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from tmem_align.audit_v1 import advanced_tracking as legacy
from tmem_align.audit_v1 import phase6_benchmark as benchmark
from tmem_align.audit_v1 import phase6_tracking as tracking

DAYS = (8, 12, 16, 20, 25, 29, 32, 36, 39)
CLI = Path(__file__).resolve().parents[2] / "scripts/run_phase6_tracking.py"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def evaluate(
    observations, truth, out, *, split="development", dataset=benchmark.INDEPENDENT, **kwargs
):
    locks = {
        "expected_observations_sha256": digest(observations),
        "expected_truth_sha256": digest(truth),
        **kwargs,
    }
    return benchmark.run(observations, truth, out, benchmark=dataset, split=split, **locks)


@pytest.fixture(scope="module")
def development(tmp_path_factory):
    work = tmp_path_factory.mktemp("phase6-development")
    data = work / "inputs"
    benchmark.write_fixture("development", data)
    obs, truth = data / "observations.json", data / "truth.json"
    out = work / "evaluation"
    report = evaluate(obs, truth, out)
    return obs, truth, out, report


def test_independent_generation_replay_and_split_isolation(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("generator called matching code")

    monkeypatch.setattr(tracking, "evaluate", forbidden)
    monkeypatch.setattr(legacy, "evaluate", forbidden)
    sets = []
    for split in ("development", "heldout"):
        doc, truth = benchmark.generate(split)
        assert (doc, truth) == benchmark.generate(split)
        labels, scenarios = benchmark.validate_truth(doc, truth, split)
        groups = doc["groups"]
        assert len(groups) >= 10 and len({g["well"] for g in groups}) > 1
        assert max(Counter(g["well"] for g in groups).values()) >= 2
        assert all(tuple(frame["day"] for frame in g["frames"]) == DAYS for g in groups)
        assert len({row["perturbation"] for row in scenarios}) == len(groups)
        assert {
            "soma_morphology",
            "repeated_motifs",
            "multi_visit_gap",
            "duplicate_like_detections",
        } <= {row["perturbation"] for row in scenarios}
        assert None in labels.values()
        assert len({key[-1] for key in labels}) == len(labels)
        assert all(
            s["channel"] == "488" and s["path"].startswith("synthetic:") for s in doc["sources"]
        )
        wire = json.dumps(doc)
        assert (
            "latent:" not in wire and "acquisition_group" not in wire and "perturbation" not in wire
        )
        assert all(s["acquisition_group"] not in wire for s in scenarios)
        scopes = {(g["well"], g["site_or_scope"]): g["frames"] for g in groups}
        for row in scenarios:
            frames = scopes[row["well"], row["site_or_scope"]]
            assert row["missing_visit_count"] == sum(f["status"] == "missing" for f in frames)
        assert any(
            f["registration_qc"] in {"fail", "unclear"} and f["status"] == "observed"
            for g in groups
            for f in g["frames"]
        )
        sets.append(
            (
                {g["well"] for g in groups},
                {g["site_or_scope"] for g in groups},
                {row["acquisition_group"] for row in scenarios},
                {key[-1] for key in labels},
                set(labels.values()) - {None},
            )
        )
    assert all(a.isdisjoint(b) for a, b in zip(*sets, strict=True))


@pytest.mark.parametrize(
    "fault", ["missing", "duplicate", "owner", "split", "scenario", "population"]
)
def test_truth_contract_rejects_bad_roster(fault):
    doc, truth = benchmark.generate("development")
    rows = truth["labels"]
    if fault == "missing":
        rows.pop()
    elif fault == "duplicate":
        rows[-1] = dict(rows[0])
    elif fault == "owner":
        a = next(r for r in rows if r["identity"] is not None)
        b = next(r for r in rows if r["site_or_scope"] != a["site_or_scope"])
        b["identity"] = a["identity"]
    elif fault == "split":
        truth["split"] = "heldout"
    elif fault == "scenario":
        truth["scenarios"][0]["missing_visit_count"] = 999
    else:
        truth["population_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        benchmark.validate_truth(doc, truth, "development")


def test_phase5_matching_parity_and_no_gap_edges(development):
    obs, _, out, report = development
    doc = json.loads(obs.read_bytes())
    old = legacy.evaluate(doc)
    new = json.loads((out / "association_outcomes.json").read_bytes())
    graphs = json.loads((out / "track_hypotheses.json").read_bytes())
    assert len(new) == len(old["links"])
    for row, previous in zip(new, old["links"], strict=True):
        assert {k: v for k, v in row.items() if k != "arms"} == {
            k: v for k, v in previous.items() if k != "arms"
        }
        assert {k: v for k, v in row["arms"].items() if k != tracking.RESCUE} == previous["arms"]
        assert DAYS.index(row["to_day"]) - DAYS.index(row["from_day"]) == 1
        if not row["shared_qc"]:
            assert row["arms"][tracking.RESCUE]["status"] == "BLOCKED"
        if row["arms"]["D"]["status"] == "PROPOSED":
            assert row["arms"][tracking.RESCUE]["target"] == row["arms"]["D"]["target"]
    assert {k: graphs[k] for k in old["graph"]} == old["graph"]
    assert len({tot["eligible_anchors"] for tot in report["totals"].values()}) == 1
    assert len({tot["true_opportunities"] for tot in report["totals"].values()}) == 1
    for method in report["totals"]:
        targets = [
            (r["well"], r["site_or_scope"], r["to_day"], r["arms"][method]["target"])
            for r in new
            if r["arms"][method]["graph_status"] == "HYPOTHESIS_EDGE"
        ]
        assert len(set(targets)) == len(targets)
        totals = report["totals"][method]
        assert totals["correct"] + totals["incorrect"] == totals["proposed"]
        assert totals["correct"] + totals["missed"] == totals["true_opportunities"]
        assert totals["correct_complete_tracks"] <= totals["eligible_complete_tracks"]


def test_replay_and_truth_isolation(tmp_path, development):
    obs, truth, out, report = development
    replay = tmp_path / "replay"
    assert evaluate(obs, truth, replay) == report
    for name, sha in report["deterministic_artifact_sha256"].items():
        assert (out / name).read_bytes() == (replay / name).read_bytes()
        assert digest(out / name) == sha
        assert stat.S_IMODE((replay / name).stat().st_mode) == 0o600
    assert (out / "benchmark_manifest.json").read_bytes() == (
        replay / "benchmark_manifest.json"
    ).read_bytes()
    assert stat.S_IMODE(replay.stat().st_mode) == 0o700
    reference = json.loads(truth.read_bytes())
    for row in reference["labels"]:
        row["identity"] = None
    path = write(tmp_path / "altered-truth.json", reference)
    changed = tmp_path / "changed"
    altered = evaluate(obs, path, changed)
    assert report["totals"]["D"]["correct"] > 0
    assert altered["totals"]["D"]["correct"] == altered["totals"]["D"]["true_opportunities"] == 0
    assert altered["totals"]["D"]["incorrect"] == report["totals"]["D"]["proposed"]
    for name in ("association_outcomes.json", "track_hypotheses.json"):
        assert (out / name).read_bytes() == (changed / name).read_bytes()


def test_shear_rescue_preserves_reserved_proposals():
    points = [(-42, -26), (-40, 28), (0, -37), (42, -15), (37, 36), (3, 6), (10, 25), (-16, -7)]
    left = {str(i): complex(x, y) for i, (x, y) in enumerate(points)}
    right = {
        f"t{i}": complex(x + 0.19 * y + 2, 0.11 * x + y - 1) for i, (x, y) in enumerate(points)
    }
    original = {k: {"status": "ABSTAINED", "target": None} for k in left}
    original["0"] = {"status": "PROPOSED", "target": "t5"}
    previous = copy.deepcopy(original)
    rescued = tracking.affine_rescue(left, right, original)
    assert original == previous and rescued["0"] == original["0"]
    assert rescued["5"]["status"] == "ABSTAINED"
    assert rescued["5"]["rescue_reason"] == "TARGET_RESERVED_BY_ORIGINAL"
    assert rescued["7"]["target"] == "t7"
    proposed = [r["target"] for r in rescued.values() if r["status"] == "PROPOSED"]
    assert len(proposed) == len(set(proposed))


@pytest.mark.parametrize(
    "kind", ["insufficient", "collinear", "ambiguous", "capped", "extrapolation"]
)
def test_affine_rescue_refuses_unsupported_or_conflicting_geometry(kind):
    positions = [
        complex(x, y)
        for x, y in [
            (-36, -25),
            (-36, 25),
            (0, -35),
            (36, -23),
            (36, 24),
            (1, 0),
            (11, 20),
            (80, 80),
        ]
    ]
    if kind == "insufficient":
        positions = positions[:4]
    elif kind == "collinear":
        positions = [complex(i * 9, 0) for i in range(8)]
    left = {str(i): z for i, z in enumerate(positions)}
    right = {"t" + k: p for k, p in left.items()}
    original = {k: {"status": "ABSTAINED", "target": None} for k in left}
    target = "7" if kind == "extrapolation" else "5" if kind == "ambiguous" else "0"
    if kind == "ambiguous":
        right["coincident"] = right["t5"]
    elif kind == "capped":
        original["0"]["hypothesis_cap_reached"] = True
    assert tracking.affine_rescue(left, right, original)[target]["status"] == "ABSTAINED"


@pytest.mark.parametrize("fault", ["wrong_hash", "nonfinite", "duplicate_key", "no_holdout_lock"])
def test_bad_input_fails_before_match_or_output(tmp_path, development, monkeypatch, fault):
    obs, truth, _, _ = development
    monkeypatch.setattr(
        tracking, "evaluate", lambda *a, **kw: pytest.fail("matched before validation")
    )
    opts = {}
    if fault == "wrong_hash":
        opts["expected_truth_sha256"] = "0" * 64
    elif fault in {"nonfinite", "duplicate_key"}:
        truth = tmp_path / "malformed.json"
        truth.write_text('{"x":NaN}' if fault == "nonfinite" else '{"x":0,"x":1}', encoding="utf-8")
    else:
        opts["split"] = "heldout"
    dest = tmp_path / "not-written"
    with pytest.raises(ValueError):
        evaluate(obs, truth, dest, **opts)
    assert not dest.exists()


def test_holdout_lock_pins_code_before_matching(tmp_path, development, monkeypatch):
    _, _, dev, report = development
    benchmark.write_fixture("heldout", tmp_path / "held")
    obs = tmp_path / "held" / "observations.json"
    truth = tmp_path / "held" / "truth.json"
    dev_path = dev / "benchmark_manifest.json"
    dest = tmp_path / "lock"
    lock = benchmark.write_lock(
        dev_path,
        dest,
        expected_development_manifest_sha256=digest(dev_path),
        heldout_observations_sha256=digest(obs),
        heldout_truth_sha256=digest(truth),
        historical_observations_sha256=benchmark.HISTORICAL_INPUTS["observations_sha256"],
        historical_truth_sha256=benchmark.HISTORICAL_INPUTS["truth_sha256"],
    )
    lock_path = dest / "benchmark_lock.json"
    assert lock["development_recommendation"] == report["development_recommendation"]
    assert lock["development_manifest_sha256"] == digest(dev_path)
    assert lock["holdout_inputs"][benchmark.INDEPENDENT] == {
        "observations_sha256": digest(obs),
        "truth_sha256": digest(truth),
    }
    monkeypatch.setattr(
        tracking, "evaluate", lambda *a, **kw: pytest.fail("matched before code lock")
    )
    changed = dict(lock["implementation_sha256"])
    changed["src/tmem_align/audit_v1/phase6_tracking.py"] = "f" * 64
    monkeypatch.setattr(benchmark, "implementation", lambda: changed)
    blocked = tmp_path / "blocked"
    with pytest.raises(ValueError, match="does not match benchmark lock"):
        evaluate(
            obs,
            truth,
            blocked,
            split="heldout",
            lock_path=lock_path,
            expected_lock_sha256=digest(lock_path),
        )
    assert not blocked.exists()


def test_historical_input_pins_and_cli_invalid_hash(tmp_path, development):
    obs, truth, _, _ = development
    assert benchmark.HISTORICAL_INPUTS == {
        "observations_sha256": "67fa2279f38cf92f778c204ca12d482a3f35103993dbc2862c7e7c6a903faad7",
        "truth_sha256": "5bccb2f3208eb3dfee2cba002fe57739f887b5f14e0448f158210639edcf9b2f",
    }
    dest = tmp_path / "cli-blocked"
    result = subprocess.run(
        [
            sys.executable,
            str(CLI),
            "evaluate",
            "--benchmark",
            "phase6_independent",
            "--split",
            "development",
            "--observations",
            str(obs),
            "--expected-observations-sha256",
            digest(obs),
            "--truth",
            str(truth),
            "--expected-truth-sha256",
            "0" * 64,
            "--out",
            str(dest),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2 and "PHASE6_BLOCKED:" in result.stderr
    assert not dest.exists()
