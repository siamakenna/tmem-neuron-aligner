"""Phase 3 admission controls; all observations and attestation references are synthetic."""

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

from tmem_align.audit_v1 import cohort_admission as admission
from tmem_align.audit_v1 import longitudinal_diagnostics as longitudinal
from tmem_align.audit_v1 import sparse_tracking_benchmark as sparse

CHECKS = (
    "acquisition_and_selectors",
    "physical_fov",
    "registered_lineage",
    "registration_and_image_quality",
    "detection_roster",
    "exact_local_488_authorization",
)
AUTH = CHECKS[-1]
ZERO = dict.fromkeys(("wells", "locations", "visits", "pairs"), 0)
SELECTOR = "series=0;scene=NA;position=1;t=0;z=NA;c=2"
REPO = Path(__file__).resolve().parents[2]


def packet(*, authentic_format=False):
    bundle = longitudinal.fixture_document()
    if authentic_format:
        bundle["evidence_type"] = "AUTHENTIC_SOURCE_METADATA"
        for group in bundle["groups"]:
            group["site_kind"] = "physical-site"
        for s in bundle["sources"]:
            s.update(container_id="synthetic-container:" + s["id"], selector=SELECTOR)
    population = sparse.population_digest(bundle)
    baseline = {
        "method": "RECORDED_PRODUCTION" if authentic_format else "FIXTURE_CONTROL_NOT_PRODUCTION",
        "implementation_sha256": "a" * 64,
        "config_sha256": "b" * 64,
        "population_sha256": population,
        "links": [],
    }
    if authentic_format:
        baseline["provenance_id"] = "SYNTHETIC_NEGATIVE_CONTROL_NOT_PRODUCTION"
    evidence = {
        "schema_version": "tmem.cohort_admission_evidence.v1",
        "evidence_type": bundle["evidence_type"],
        "experiment_id": "synthetic-experiment",
        "plate_id": "synthetic-plate",
        "population_sha256": population,
        "visits": [],
    }
    for group in bundle["groups"]:
        scope = {k: group[k] for k in ("well", "site_or_scope")}
        for f in group["frames"]:
            evidence["visits"].append(
                {
                    **scope,
                    "day": f["day"],
                    "acquisition_id": f"synthetic:{group['case_id']}:{f['day']}",
                    "checks": {
                        check: {"status": "VERIFIED", "receipt_ref": "synthetic-control:" + check}
                        for check in CHECKS
                    },
                }
            )
            i = sparse.DAYS.index(f["day"])
            if i + 1 < len(sparse.DAYS):
                baseline["links"].extend(
                    {
                        **scope,
                        "from_day": f["day"],
                        "to_day": sparse.DAYS[i + 1],
                        "from_detection": d["detection_id"],
                        "to_detection": None,
                        "status": "NO_CANDIDATE",
                        "score": None,
                        "flags": [],
                    }
                    for d in f["detections"]
                )
    bundle["baseline"] = baseline
    return bundle, evidence


def refresh(bundle, evidence):
    digest = sparse.population_digest(bundle)
    bundle["baseline"]["population_sha256"] = digest
    evidence["population_sha256"] = digest


def select(rows, scope, day, key="day"):
    return next(r for r in rows if r["site_or_scope"] == "fixture:" + scope and r[key] == day)


def frame(bundle, scope, day):
    g = next(g for g in bundle["groups"] if g["case_id"] == scope)
    return next(f for f in g["frames"] if f["day"] == day)


def source(bundle, scope, day, role="original"):
    f = frame(bundle, scope, day)
    return next(
        s
        for s in bundle["sources"]
        if (s["id"], s["frame_id"]) == (f[role + "_source_id"], f[role + "_frame_id"])
    )


def pair(report, scope="ordinary", day=8):
    return select(report["pairs"], scope, day, "from_day")


def visit(report, scope, day):
    return select(report["visits"], scope, day)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(tmp_path, bundle, evidence, label):
    paths = [tmp_path / (label + suffix) for suffix in ("-bundle.json", "-evidence.json")]
    for p, obj in zip(paths, (bundle, evidence), strict=True):
        p.write_text(json.dumps(obj), encoding="utf-8")
    return paths


def locks(paths):
    return dict(
        zip(("expected_bundle_sha256", "expected_evidence_sha256"), map(digest, paths), strict=True)
    )


def test_fixture_is_multiwell_but_never_authentic(monkeypatch):
    bundle, evidence = packet()
    before = copy.deepcopy((bundle, evidence))
    for s in bundle["sources"]:
        s["path"] = "/no-such-pixel-file.nd2"
    refresh(bundle, evidence)
    before = copy.deepcopy((bundle, evidence))

    def forbidden(*args, **kwargs):
        pytest.fail("Tracking or file opening must not run during in-memory admission")

    monkeypatch.setattr(sparse, "compare", forbidden)
    monkeypatch.setattr(sparse, "baseline_snapshot", forbidden)
    monkeypatch.setattr(longitudinal, "evaluate", forbidden)
    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(os, "open", forbidden)
    report = admission.evaluate(bundle, evidence)
    assert (bundle, evidence) == before
    assert report["declared"] == {"groups": 5, "visits": 45, "pairs": 40}
    assert report["fixture_control_admitted"] == {
        "wells": 4,
        "locations": 5,
        "visits": 40,
        "pairs": 34,
    }
    assert report["authentic_admitted"] == ZERO
    assert report["authentic_multiwell_admission"] == "BLOCKED"
    assert report["input_lock"] == report["authentic_method_comparison"] == "NOT_EVALUATED"
    assert report["baseline"]["executed_here"] is False
    assert [
        (r["from_day"], r["to_day"])
        for r in report["pairs"]
        if r["site_or_scope"] == "fixture:ordinary"
    ] == list(pairwise(sparse.DAYS))


def test_visit_reasons_keep_missing_unrecorded_unclear_failed_separate():
    bundle, evidence = packet()
    report = admission.evaluate(bundle, evidence)
    for day, status, reason in (
        (16, "BLOCKED", "FRAME_MISSING"),
        (20, "INCOMPLETE", "REGISTRATION_QC_UNCLEAR"),
        (29, "INCOMPLETE", "FRAME_UNRECORDED"),
        (32, "BLOCKED", "REGISTRATION_QC_FAILED"),
    ):
        row = visit(report, "failed-missing", day)
        assert row["status"] == status and reason in row["reasons"]
    assert not any(x[2:] == (12, 20) for x in report["admitted_pairs"])


@pytest.mark.parametrize(
    ("change", "status", "reason"),
    [
        (None, "INCOMPLETE", "MISSING"),
        ("NOT_EVALUATED", "INCOMPLETE", "NOT_EVALUATED"),
        ("BLOCKED", "BLOCKED", "BLOCKED"),
    ],
)
def test_authorization_dispositions(change, status, reason):
    bundle, evidence = packet()
    check = visit(evidence, "ordinary", 8)["checks"]
    if change is None:
        del check[AUTH]
    else:
        check[AUTH] = {"status": change, "receipt_ref": None}
    report = admission.evaluate(bundle, evidence)
    assert pair(report)["status"] == status
    assert "FROM:EXACT_LOCAL_488_AUTHORIZATION_" + reason in pair(report)["reasons"]
    assert pair(report, "crowded")["status"] == "VERIFIED"


@pytest.mark.parametrize("empty", [False, True])
def test_observed_empty_is_not_all_qc_failed(empty):
    bundle, evidence = packet()
    detections = frame(bundle, "ordinary", 39)["detections"]
    if empty:
        detections.clear()
    else:
        detections[0]["qc"] = "fail"
    refresh(bundle, evidence)
    row = pair(admission.evaluate(bundle, evidence), "ordinary", 36)
    assert row["destination_observed_empty"] is empty
    assert row["status"] == ("VERIFIED" if empty else "BLOCKED")
    if not empty:
        assert "NONEMPTY_DESTINATION_ALL_DETECTIONS_QC_FAILED" in row["reasons"]


@pytest.mark.parametrize(
    ("mutation", "expected", "reason"),
    [
        ("remove", "INCOMPLETE", "MATCHED_BASELINE_ANCHOR_MISSING"),
        ("missing", "BLOCKED", "MATCHED_BASELINE_ANCHOR_MISSING"),
        ("qc_blocked", "BLOCKED", "MATCHED_BASELINE_ANCHOR_QC_BLOCKED"),
        ("bad_target", "BLOCKED", "MATCHED_BASELINE_DESTINATION_QC_FAILED"),
    ],
)
def test_exact_anchor_and_proposed_destination_qc(mutation, expected, reason):
    bundle, evidence = packet()
    links = bundle["baseline"]["links"]
    row = select(links, "neighborhood", 8, "from_day")
    if mutation == "remove":
        links.remove(row)
    elif mutation == "bad_target":
        target = frame(bundle, "neighborhood", 12)["detections"][0]
        target["qc"] = "fail"
        row.update(status="PROPOSED", to_detection=target["detection_id"])
        refresh(bundle, evidence)
    else:
        row["status"] = mutation.upper()
    actual = pair(admission.evaluate(bundle, evidence), "neighborhood")
    assert actual["status"] == expected and reason in actual["reasons"]


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        ("duplicate", "Duplicate evidence visit"),
        ("group", "Unknown evidence group"),
        ("population", "population mismatch"),
        ("kind", "kind mismatch"),
        ("unknown_ref", "receipt reference"),
        ("reporter", "reporter"),
        ("ownership", "source"),
    ],
)
def test_reject_invalid_evidence_or_sparse_provenance(mutation, error):
    bundle, evidence = packet()
    row = evidence["visits"][0]
    if mutation == "duplicate":
        evidence["visits"].append(row)
    elif mutation == "group":
        row["site_or_scope"] = "synthetic-unknown-location"
    elif mutation == "population":
        evidence["population_sha256"] = "0" * 64
    elif mutation == "kind":
        evidence["evidence_type"] = "AUTHENTIC_SOURCE_METADATA"
    elif mutation == "unknown_ref":
        row["checks"][AUTH]["receipt_ref"] = "UNKNOWN"
    elif mutation == "reporter":
        frame(bundle, "ordinary", 8)["detections"][0]["reporter_intensity"] = 15
    else:
        f = frame(bundle, "ordinary", 8)
        f["original_source_id"] = frame(bundle, "ordinary", 12)["original_source_id"]
    with pytest.raises(ValueError, match=f"(?i){error}"):
        admission.evaluate(bundle, evidence)


def test_authentic_format_negative_control_rejects_scope_selector_and_wrong_snapshot():
    bundle, evidence = packet(authentic_format=True)
    group = next(g for g in bundle["groups"] if g["case_id"] == "ordinary")
    group["site_kind"] = "stored-selector"
    source(bundle, "ordinary", 8)["selector"] = SELECTOR.replace("position=1", "position=01")
    refresh(bundle, evidence)
    report = admission.evaluate(bundle, evidence)
    assert report["authentic_admitted"] == ZERO
    assert report["baseline"]["reason"] == "PRODUCTION_SNAPSHOT_MISMATCH"
    assert set(visit(report, "ordinary", 8)["reasons"]) == {
        "PHYSICAL_SCOPE_UNRESOLVED",
        "ORIGINAL_SELECTOR_MISSING_OR_UNSUPPORTED",
    }
    assert pair(report, "neighborhood")["reasons"] == ["PRODUCTION_SNAPSHOT_MISMATCH"]


def test_acquisition_alias_blocks_both_scopes_not_distinct_selectors():
    bundle, evidence = packet(authentic_format=True)
    src1, src2 = (source(bundle, scope, 8) for scope in ("ordinary", "neighborhood"))
    src2["sha256"] = src1["sha256"]
    visit(evidence, "neighborhood", 8)["acquisition_id"] = visit(evidence, "ordinary", 8)[
        "acquisition_id"
    ]
    refresh(bundle, evidence)
    report = admission.evaluate(bundle, evidence)
    for scope in ("ordinary", "neighborhood"):
        row = visit(report, scope, 8)
        assert row["status"] == "BLOCKED"
        assert "DUPLICATE_ACQUISITION_OBSERVATION" in row["reasons"]
    src2["selector"] = SELECTOR.replace("position=1", "position=2")
    refresh(bundle, evidence)
    report = admission.evaluate(bundle, evidence)
    for scope in ("ordinary", "neighborhood"):
        assert visit(report, scope, 8)["status"] == "VERIFIED"
    assert report["authentic_admitted"] == ZERO  # Wrong frozen snapshot remains blocked.


def test_cli_locks_private_output_and_refuses_overwrite(tmp_path):
    paths = write(tmp_path, *packet(), "valid")
    opts = locks(paths)
    out = tmp_path / "out"
    args = [
        sys.executable,
        str(REPO / "scripts/run_cohort_admission.py"),
        "--bundle",
        str(paths[0]),
        "--evidence",
        str(paths[1]),
        "--expected-bundle-sha256",
        opts["expected_bundle_sha256"],
        "--expected-evidence-sha256",
        opts["expected_evidence_sha256"],
        "--out",
        str(out),
    ]
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert "method comparison not evaluated" in result.stdout
    manifest = out / "MULTIWELL_COHORT_MANIFEST.json"
    assert list(out.iterdir()) == [manifest]
    assert stat.S_IMODE(manifest.stat().st_mode) == 0o600
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    original = manifest.read_bytes()
    assert json.loads(original)["input_lock"] == "VERIFIED"
    assert subprocess.run(args, capture_output=True, check=False).returncode == 2
    assert manifest.read_bytes() == original


@pytest.mark.parametrize("mutation", ["digest", "duplicate", "symlink", "fifo", "output_symlink"])
def test_unsafe_metadata_or_destination_never_writes(tmp_path, mutation):
    paths = write(tmp_path, *packet(), "invalid")
    opts = locks(paths)
    out = tmp_path / "out"
    if mutation == "digest":
        paths[1].write_bytes(paths[1].read_bytes() + b" ")
    elif mutation == "duplicate":
        paths[1].write_bytes(b'{"schema_version":1,"schema_version":2}')
        opts = locks(paths)
    elif mutation in {"symlink", "fifo"}:
        target = tmp_path / "alternate.json"
        if mutation == "symlink":
            target.symlink_to(paths[1])
        else:
            os.mkfifo(target)
        paths[1] = target
    else:
        out.symlink_to(tmp_path / "missing")
    with pytest.raises((ValueError, OSError)):
        admission.run(*paths, out, **opts)
    assert not out.exists()


def test_nested_key_and_input_row_order_lock_same_semantic_cohort(tmp_path):
    bundle, evidence = packet()
    first = write(tmp_path, bundle, evidence, "one")
    for rows in (
        bundle["groups"],
        bundle["sources"],
        bundle["baseline"]["links"],
        evidence["visits"],
    ):
        rows.reverse()
    for group in bundle["groups"]:
        group["frames"].reverse()
        for f in group["frames"]:
            f["detections"].reverse()

    def reverse_keys(obj):
        if isinstance(obj, dict):
            return {k: reverse_keys(v) for k, v in reversed(list(obj.items()))}
        if isinstance(obj, list):
            return list(map(reverse_keys, obj))
        return obj

    second = write(tmp_path, reverse_keys(bundle), reverse_keys(evidence), "two")
    outputs = [tmp_path / x for x in ("one-out", "two-out")]
    manifests = []
    for paths, out in zip((first, second), outputs, strict=True):
        report = admission.run(*paths, out, **locks(paths))
        raw = (out / "MULTIWELL_COHORT_MANIFEST.json").read_bytes()
        for key in ("bundle_sha256", "evidence_sha256"):
            old = json.dumps(key).encode() + b": " + json.dumps(report[key]).encode()
            assert raw.count(old) == 1
            raw = raw.replace(old, json.dumps(key).encode() + b': "<raw-lock>"')
        manifests.append(raw)
    assert locks(first) != locks(second)
    assert manifests[0] == manifests[1]
