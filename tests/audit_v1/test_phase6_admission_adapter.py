"""Phase 6 exact admission and review controls using only invented declarations."""

import copy
import hashlib
import json
import os
import stat
import subprocess
import sys
from itertools import pairwise
from pathlib import Path

import pytest

from tmem_align.audit_v1 import advanced_tracking as legacy
from tmem_align.audit_v1 import phase6_admission_adapter as adapter
from tmem_align.audit_v1 import phase6_benchmark as benchmark
from tmem_align.audit_v1 import phase6_tracking as tracking
from tmem_align.audit_v1 import sparse_tracking_benchmark as sparse

CHECKS = (
    "acquisition_and_selectors",
    "physical_fov",
    "registered_lineage",
    "registration_and_image_quality",
    "detection_roster",
    "exact_local_488_authorization",
)
RECEIPT = "invented-written-permission"
AUTH = CHECKS[-1]
NO_IMAGE = "/invented-phase6-test-no-pixels/"
CLI = Path(__file__).resolve().parents[2] / "scripts/run_phase6_tracking.py"


def scope(row):
    return row["well"], row["site_or_scope"]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def invented():
    bundle, truth = benchmark.generate("development")
    selected = {
        scope(row)
        for row in truth["scenarios"]
        if row["perturbation"]
        in {"reference", "stage_displacement", "registration_error", "multi_visit_gap"}
    }
    bundle["groups"] = [group for group in bundle["groups"] if scope(group) in selected]
    bundle["selection"]["case_ids"] = [g["case_id"] for g in bundle["groups"]]
    used = {
        f[role + "_source_id"]
        for g in bundle["groups"]
        for f in g["frames"]
        if f["status"] == "observed"
        for role in ("original", "registered")
    }
    bundle["sources"] = [s for s in bundle["sources"] if s["id"] in used]
    for row in bundle["sources"]:
        row["path"] = NO_IMAGE + row["id"] + ".nd2"
    return bundle


def packet(base, *, authentic=False):
    bundle = copy.deepcopy(base)
    bundle["evidence_type"] = "AUTHENTIC_SOURCE_METADATA" if authentic else "SOFTWARE_FIXTURE_ONLY"
    if authentic:
        for group in bundle["groups"]:
            group["site_kind"] = "physical-site"
        snapshot = sparse.baseline_snapshot()["file_sha256"]
        tracker = snapshot["scripts/make_soma_anchored_bbox_movies_v2.py"]
        config = snapshot["configs/unified_tmem_frozen.json"]
    else:
        tracker, config = "a" * 64, "b" * 64
    population = sparse.population_digest(bundle)
    evidence = {
        "schema_version": "tmem.cohort_admission_evidence.v1",
        "evidence_type": bundle["evidence_type"],
        "experiment_id": "invented-experiment",
        "plate_id": "invented-plate",
        "population_sha256": population,
        "visits": [],
    }
    baseline = {
        "method": "RECORDED_PRODUCTION" if authentic else "FIXTURE_CONTROL_NOT_PRODUCTION",
        "provenance_id": "invented-reference-never-production",
        "implementation_sha256": tracker,
        "config_sha256": config,
        "population_sha256": population,
        "links": [],
    }
    for group in bundle["groups"]:
        well, site = scope(group)
        for frame in group["frames"]:
            if frame["status"] != "observed":
                continue
            evidence["visits"].append(
                {
                    "well": well,
                    "site_or_scope": site,
                    "day": frame["day"],
                    "acquisition_id": "invented-acquisition:" + site,
                    "checks": {
                        key: {"status": "VERIFIED", "receipt_ref": RECEIPT} for key in CHECKS
                    },
                }
            )
        for left, right in pairwise(group["frames"]):
            if left["registration_qc"] != "pass" or right["registration_qc"] != "pass":
                continue
            for row in left["detections"]:
                if row["qc"] == "pass":
                    baseline["links"].append(
                        {
                            "well": well,
                            "site_or_scope": site,
                            "from_day": left["day"],
                            "to_day": right["day"],
                            "from_detection": row["detection_id"],
                            "status": "NO_CANDIDATE",
                            "to_detection": None,
                            "score": None,
                            "flags": [],
                        }
                    )
    bundle["baseline"] = baseline
    return bundle, evidence


def rebind(bundle, evidence):
    population = sparse.population_digest(bundle)
    bundle["baseline"]["population_sha256"] = population
    evidence["population_sha256"] = population


def approval(bundle, evidence, bundle_path, evidence_path):
    by_source = {(s["id"], s["frame_id"]): s for s in bundle["sources"]}
    acquisitions = {(*scope(v), v["day"]): v["acquisition_id"] for v in evidence["visits"]}
    sources = []
    for group in bundle["groups"]:
        well, site = scope(group)
        for f in group["frames"]:
            if f["status"] != "observed":
                continue
            for role in ("original", "registered"):
                key = f[role + "_source_id"], f[role + "_frame_id"]
                source = by_source[key]
                sources.append(
                    {
                        "well": well,
                        "site_or_scope": site,
                        "day": f["day"],
                        "role": role,
                        "acquisition_id": acquisitions.get(
                            (well, site, f["day"]), "missing-acquisition"
                        ),
                        **{
                            key: source.get(key)
                            for key in (
                                "id",
                                "frame_id",
                                "container_id",
                                "selector",
                                "sha256",
                                "path",
                            )
                        },
                    }
                )
    return {
        "schema_version": "tmem.phase6_local_clearance.v1",
        "decision": "APPROVED",
        "purpose": "LOCAL_488_METADATA_ONLY"
        if bundle["evidence_type"] == "AUTHENTIC_SOURCE_METADATA"
        else "FIXTURE_CONTROL_ONLY",
        "evidence_type": bundle["evidence_type"],
        "receipt_id": RECEIPT,
        "authority_ref": "invented-authority",
        "experiment_id": evidence["experiment_id"],
        "plate_id": evidence["plate_id"],
        "bundle_sha256": digest(bundle_path),
        "evidence_sha256": digest(evidence_path),
        "sources": sources,
    }


def lock_files(tmp, bundle, evidence, change=lambda x: None):
    bp = save(tmp / "bundle.json", bundle)
    ep = save(tmp / "evidence.json", evidence)
    clearance = approval(bundle, evidence, bp, ep)
    change(clearance)
    wp = save(tmp / "clearance.json", clearance)
    return (bp, ep, wp), {
        "expected_bundle_sha256": digest(bp),
        "expected_evidence_sha256": digest(ep),
        "expected_authorization_sha256": digest(wp),
    }


def forbid_source_access(monkeypatch):
    def guard(call):
        def wrapped(file, *args, **kwargs):
            if isinstance(file, (str, bytes, os.PathLike)):
                assert NO_IMAGE not in os.fsdecode(file), "Attempted to open a pixel source"
            return call(file, *args, **kwargs)

        return wrapped

    monkeypatch.setattr(Path, "open", guard(Path.open))
    monkeypatch.setattr(os, "open", guard(os.open))


def forbidden_match(*args, **kwargs):
    pytest.fail("Ran matching before final admission")


def test_admitted_multiwell_runs_all_arms_without_pixel_reads(tmp_path, invented, monkeypatch):
    bundle, evidence = packet(invented)
    paths, locks = lock_files(tmp_path, bundle, evidence)
    forbid_source_access(monkeypatch)
    original = legacy.constellation
    coordinates = {
        d["detection_id"]: (*scope(group), f["day"])
        for group in bundle["groups"]
        for f in group["frames"]
        for d in f["detections"]
    }
    called = []

    def record(left, right):
        seen_left, seen_right = [
            {coordinates[k] for k in collection} for collection in (left, right)
        ]
        assert len(seen_left) <= 1 and len(seen_right) <= 1
        if seen_left and seen_right:
            a, b = next(iter(seen_left)), next(iter(seen_right))
            assert a[:2] == b[:2]
            called.append((*a, b[-1]))
        return original(left, right)

    monkeypatch.setattr(legacy, "constellation", record)
    out = tmp_path / "results"
    result = adapter.run(*paths, out, mode="fixture", **locks)
    assert result["authentic_comparison"] == result["accuracy"] == "NOT_EVALUATED"
    assert result["frozen_production"] == "FIXTURE_CONTROL_NOT_PRODUCTION"
    assert set(result["methods"]) == {"A", *legacy.METHODS, tracking.RESCUE}
    assert result["admission"]["fixture_control_admitted"]["wells"] >= 2
    assert result["admission"]["fixture_control_admitted"]["locations"] == 4
    assert result["admission"]["authentic_admitted"]["wells"] == 0
    pairs = {tuple(row) for row in result["admission"]["admitted_pairs"]}
    assert called and set(called) >= pairs
    for well, site, a, b in called:
        if (well, site, a, b) not in pairs:
            middle = sparse.DAYS[sparse.DAYS.index(a) + 1]
            assert (well, site, a, middle) in pairs and (well, site, middle, b) in pairs
    anchors = json.loads((out / "association_outcomes.json").read_bytes())
    included = [row for row in anchors if row["shared_qc"]]
    assert included and len(included) < len(anchors)
    assert all(set(row["arms"]) == set(result["methods"]) for row in included)
    assert all(row["arms"]["A"]["status"] == "NO_CANDIDATE" for row in included)
    assert all(
        summary["eligible_anchors"] == len(included)
        for summary in result["method_summary"].values()
    )
    queue = json.loads((out / "blinded_review_queue.json").read_bytes())
    assert queue["labels_included"] is queue["predictions_included"] is False
    assert {r["epoch"] for r in queue["rows"]} == {"early", "middle", "late", "full"}
    assert any(r["anchor_detection"] is None for r in queue["rows"] if r["epoch"] != "full")
    assert all(
        not ({"arms", "prediction", "identity", "target_detection"} & row.keys())
        for row in queue["rows"]
    )
    replay = tmp_path / "replay"
    assert adapter.run(*paths, replay, mode="fixture", **locks) == result
    for file, expected in result["deterministic_artifact_sha256"].items():
        assert (out / file).read_bytes() == (replay / file).read_bytes()
        assert digest(out / file) == expected and stat.S_IMODE((out / file).stat().st_mode) == 0o600
    assert stat.S_IMODE(out.stat().st_mode) == 0o700


@pytest.mark.parametrize(
    "fault",
    [
        "digest",
        "decision",
        "purpose",
        "authority",
        "receipt",
        "path",
        "selector",
        "wrong_scope",
        "missing",
        "duplicate",
        "surplus",
        "packet_hash",
        "incomplete",
        "missing_anchor",
        "mixed",
    ],
)
def test_admission_failures_do_not_invoke_matchers_or_write(tmp_path, invented, monkeypatch, fault):
    bundle, evidence = packet(invented)
    if fault == "incomplete":
        evidence["visits"][0]["checks"].pop("detection_roster")
    elif fault == "missing_anchor":
        bundle["baseline"]["links"].pop(0)
    elif fault == "mixed":
        evidence["evidence_type"] = "AUTHENTIC_SOURCE_METADATA"

    def change(written):
        values = {
            "decision": ("decision", "DENIED"),
            "purpose": ("purpose", "LOCAL_488_METADATA_ONLY"),
            "authority": ("authority_ref", "TBD"),
            "receipt": ("receipt_id", "other-receipt"),
            "packet_hash": ("evidence_sha256", "0" * 64),
        }
        if fault in values:
            key, value = values[fault]
            written[key] = value
        elif fault in {"path", "selector", "wrong_scope"}:
            key = "well" if fault == "wrong_scope" else fault
            written["sources"][0][key] = "different-value"
        elif fault == "missing":
            written["sources"].pop()
        elif fault == "duplicate":
            written["sources"].append(dict(written["sources"][0]))
        elif fault == "surplus":
            written["sources"].append({**written["sources"][0], "id": "not-in-bundle"})

    paths, locks = lock_files(tmp_path, bundle, evidence, change)
    if fault == "digest":
        locks["expected_authorization_sha256"] = "0" * 64
    monkeypatch.setattr(tracking, "_evaluate", forbidden_match)
    monkeypatch.setattr(sparse, "compare", forbidden_match)
    out = tmp_path / "not-created"
    with pytest.raises(ValueError):
        adapter.run(*paths, out, mode="fixture", **locks)
    assert not out.exists()


@pytest.mark.parametrize("fault", ["frozen", "physical_site", "bad_selector", "alias", "reporter"])
def test_authentic_format_negative_controls_are_never_evaluated(
    tmp_path, invented, monkeypatch, fault
):
    bundle, evidence = packet(invented, authentic=True)
    if fault == "frozen":
        bundle["baseline"]["config_sha256"] = "0" * 64
    elif fault == "physical_site":
        bundle["groups"][0]["site_kind"] = "stored-selector"
        rebind(bundle, evidence)
    elif fault == "bad_selector":
        bundle["sources"][0]["selector"] = "noncanonical"
        rebind(bundle, evidence)
    elif fault == "alias":
        group = bundle["groups"][0]
        a, b = group["frames"][:2]
        by_id = {s["id"]: s for s in bundle["sources"]}
        src, dest = (by_id[f["original_source_id"]] for f in (a, b))
        # Different container IDs defeat the lower-level container alias check;
        # the authentic acquisition/hash/selector combination still conflicts.
        dest.update(
            container_id="another-container", sha256=src["sha256"], selector=src["selector"]
        )
        rebind(bundle, evidence)
    else:
        bundle["groups"][0]["frames"][0]["detections"][0]["channel"] = "561"
    paths, locks = lock_files(tmp_path, bundle, evidence)
    monkeypatch.setattr(tracking, "_evaluate", forbidden_match)
    with pytest.raises(ValueError):
        adapter.run(*paths, tmp_path / "blocked", mode="authentic", **locks)
    assert not (tmp_path / "blocked").exists()


@pytest.mark.parametrize("same_locator", [True, False], ids=["same-path", "renamed-path"])
def test_relabeling_acquisition_and_container_cannot_hide_an_original_alias(
    tmp_path, invented, monkeypatch, same_locator
):
    bundle, evidence = packet(invented, authentic=True)
    group = bundle["groups"][0]
    first, second = group["frames"][:2]
    by_id = {s["id"]: s for s in bundle["sources"]}
    original, renamed = (by_id[f["original_source_id"]] for f in (first, second))
    renamed.update(
        container_id="renamed-original-container",
        sha256=original["sha256"],
        selector=original["selector"],
    )
    if same_locator:
        renamed["path"] = original["path"]
    next(r for r in evidence["visits"] if scope(r) == scope(group) and r["day"] == second["day"])[
        "acquisition_id"
    ] = "renamed-original-acquisition"
    rebind(bundle, evidence)
    paths, locks = lock_files(tmp_path, bundle, evidence)
    monkeypatch.setattr(tracking, "_evaluate", forbidden_match)
    monkeypatch.setattr(sparse, "compare", forbidden_match)
    out = tmp_path / "alias-must-not-write"
    with pytest.raises(ValueError):
        adapter.run(*paths, out, mode="authentic", **locks)
    assert not out.exists()


def test_identical_registered_derivatives_at_distinct_locators_are_admitted(tmp_path, invented):
    bundle, evidence = packet(invented, authentic=True)
    first, second = bundle["groups"][:2]
    by_id = {s["id"]: s for s in bundle["sources"]}
    a, b = (by_id[g["frames"][0]["registered_source_id"]] for g in (first, second))
    assert a["selector"] == b["selector"] and a["path"] != b["path"]
    assert (
        len(
            {
                v["acquisition_id"]
                for v in evidence["visits"]
                if scope(v) in {scope(first), scope(second)}
                and v["day"] == first["frames"][0]["day"]
            }
        )
        == 2
    )
    b.update(container_id="independent-invented-registered-copy", sha256=a["sha256"])
    rebind(bundle, evidence)
    paths, locks = lock_files(tmp_path, bundle, evidence)
    report = adapter.run(*paths, tmp_path / "metadata", mode="authentic", **locks)
    admitted = {tuple(pair) for pair in report["admission"]["admitted_pairs"]}
    assert all(
        (*scope(g), g["frames"][0]["day"], g["frames"][1]["day"]) in admitted
        for g in (first, second)
    )
    assert report["accuracy"] == "NOT_EVALUATED"


def test_same_indexed_locator_cannot_claim_two_digests_in_one_visit(
    tmp_path, invented, monkeypatch
):
    bundle, evidence = packet(invented)
    frame = bundle["groups"][0]["frames"][0]
    by_id = {s["id"]: s for s in bundle["sources"]}
    original = by_id[frame["original_source_id"]]
    registered = by_id[frame["registered_source_id"]]
    assert (
        original["selector"] == registered["selector"]
        and original["sha256"] != registered["sha256"]
    )
    registered["path"] = original["path"]
    rebind(bundle, evidence)
    paths, locks = lock_files(tmp_path, bundle, evidence)
    monkeypatch.setattr(tracking, "_evaluate", forbidden_match)
    out = tmp_path / "digest-conflict"
    with pytest.raises(ValueError, match="indexed locator"):
        adapter.run(*paths, out, mode="fixture", **locks)
    assert not out.exists()


def test_qc_excluded_recorded_proposal_never_enters_distance_matching(
    tmp_path, invented, monkeypatch
):
    bundle, evidence = packet(invented)
    group, left, right = next(
        (g, a, b)
        for g in bundle["groups"]
        for a, b in pairwise(g["frames"])
        if a["registration_qc"] == "pass" and b["registration_qc"] == "fail"
    )
    anchor = next(d for d in left["detections"] if d["qc"] == "pass")
    target = next(d for d in right["detections"] if d["qc"] == "pass")
    bundle["baseline"]["links"].append(
        {
            "well": group["well"],
            "site_or_scope": group["site_or_scope"],
            "from_day": left["day"],
            "to_day": right["day"],
            "from_detection": anchor["detection_id"],
            "to_detection": target["detection_id"],
            "status": "PROPOSED",
            "score": None,
            "flags": [],
        }
    )
    paths, locks = lock_files(tmp_path, bundle, evidence)
    original_files = [p.read_bytes() for p in paths]
    original_evaluate, original_distance = tracking._evaluate, sparse._distance
    distance_calls = []

    def record_distance(a, b):
        distance_calls.append((a["detection_id"], b["detection_id"]))
        return original_distance(a, b)

    def verify_canonical_unchanged(canonical, **kwargs):
        before = copy.deepcopy(canonical)
        output = original_evaluate(canonical, **kwargs)
        assert canonical == before
        return output

    monkeypatch.setattr(sparse, "_distance", record_distance)
    monkeypatch.setattr(tracking, "_evaluate", verify_canonical_unchanged)
    out = tmp_path / "qc-aware"
    result = adapter.run(*paths, out, mode="fixture", **locks)
    assert (*scope(group), left["day"], right["day"]) not in {
        tuple(row) for row in result["admission"]["admitted_pairs"]
    }
    assert distance_calls, "Positive control: an admitted pair must reach sparse distance"
    excluded_ids = {d["detection_id"] for d in right["detections"]}
    unexpected = [call for call in distance_calls if excluded_ids.intersection(call)]
    assert not unexpected, f"Excluded visit leaked into sparse distance: {unexpected}"
    assert [p.read_bytes() for p in paths] == original_files


def test_invented_authentic_format_reports_agreement_never_accuracy(
    tmp_path, invented, monkeypatch
):
    # Invented coordinates with authentic schema shape, not real evidence or clearance.
    paths, locks = lock_files(tmp_path, *packet(invented, authentic=True))
    forbid_source_access(monkeypatch)
    out = tmp_path / "metadata-only"
    result = adapter.run(*paths, out, mode="authentic", **locks)
    assert result["accuracy"] == "NOT_EVALUATED"
    assert result["reference_labels"] == "UNAVAILABLE"
    assert result["authentic_comparison"] == "EVALUATED_METADATA_AGREEMENT_ONLY"
    assert result["frozen_production"] == "RECORDED_NOT_EXECUTED"
    assert result["admission"]["baseline"]["executed_here"] is False
    assert result["experimental_affine"] is False
    assert tracking.RESCUE not in result["methods"]
    ledger = json.loads((out / "association_outcomes.json").read_bytes())
    assert all(
        r["arms"]["A"]["reason"] == "EXACT_RECORDED_FROZEN_PRODUCTION_NOT_EXECUTED"
        for r in ledger
        if r["shared_qc"]
    )


def test_invented_authentic_format_requires_explicit_affine_opt_in(tmp_path, invented):
    paths, locks = lock_files(tmp_path, *packet(invented, authentic=True))
    report = adapter.run(
        *paths, tmp_path / "explicit-affine", mode="authentic", experimental_affine=True, **locks
    )
    assert report["experimental_affine"] is True
    assert tracking.RESCUE in report["methods"]
    assert report["accuracy"] == "NOT_EVALUATED"


def test_comparator_geometry_ignores_recorded_links_and_metadata_scores(tmp_path, invented):
    bundle, evidence = packet(invented)
    paths, locks = lock_files(tmp_path, bundle, evidence)
    initial = tmp_path / "initial"
    adapter.run(*paths, initial, mode="fixture", **locks)
    row = bundle["baseline"]["links"][0]
    group = next(g for g in bundle["groups"] if scope(g) == scope(row))
    target_frame = next(f for f in group["frames"] if f["day"] == row["to_day"])
    target = next(d for d in target_frame["detections"] if d["qc"] == "pass")
    row.update(status="PROPOSED", to_detection=target["detection_id"], score=90_000)
    target.update(score=80_000, score_kind="invented-shape-quality")
    rebind(bundle, evidence)
    paths, locks = lock_files(tmp_path, bundle, evidence)
    changed = tmp_path / "changed"
    adapter.run(*paths, changed, mode="fixture", **locks)
    ledgers = [
        json.loads((out / "association_outcomes.json").read_bytes()) for out in (initial, changed)
    ]
    assert any(a["arms"]["A"] != b["arms"]["A"] for a, b in zip(*ledgers, strict=True))
    assert [{k: v for k, v in item["arms"].items() if k != "A"} for item in ledgers[0]] == [
        {k: v for k, v in item["arms"].items() if k != "A"} for item in ledgers[1]
    ]


def test_cli_runs_fixture_and_explicitly_rejects_authentic_mode(tmp_path, invented):
    paths, locks = lock_files(tmp_path, *packet(invented))
    command = [sys.executable, str(CLI), "adapt"]
    for name, path in zip(("bundle", "evidence", "authorization"), paths, strict=True):
        command.extend(
            (f"--{name}", str(path), f"--expected-{name}-sha256", locks[f"expected_{name}_sha256"])
        )
    blocked = tmp_path / "blocked-cli"
    result = subprocess.run(
        [*command, "--mode", "authentic", "--out", str(blocked)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2 and "PHASE6_BLOCKED:" in result.stderr and not blocked.exists()
    out = tmp_path / "fixture-cli"
    result = subprocess.run(
        [*command, "--mode", "fixture", "--out", str(out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "NOT_EVALUATED" in result.stdout and (out / "adapter_manifest.json").is_file()
