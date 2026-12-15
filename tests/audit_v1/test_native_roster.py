"""Small software-only 488 roster and exact-source controls."""

import copy
import hashlib
import io
import json
from pathlib import Path

import numpy as np
import pytest
from click.testing import CliRunner

from tmem_align import researcher, source_context
from tmem_align.audit_v1 import phase6_benchmark, sparse_tracking_benchmark
from tmem_align.cli import main
from tmem_align.native import roster
from tmem_align.native.segmentation import segmentation_array_sha256

ROOT = Path(__file__).resolve().parents[2]
REGISTERED_SELECTOR = "series=NA;scene=NA;position=NA;t=NA;z=NA;c=2"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def plane_lock(payload):
    array = np.load(io.BytesIO(payload), allow_pickle=False)
    return {"file_sha256": sha(payload), "array_sha256": segmentation_array_sha256(array)}


def roster_request(fixture="two_nuclei", *, registered=False):
    shape = [48, 56]
    payload = roster.fixture_plane_bytes(fixture)
    request = {
        "schema_version": "tmem.nuclear_roster_request.v1",
        "evidence_type": "SOFTWARE_FIXTURE_ONLY",
        "fixture": fixture,
        "well": "E05",
        "site_or_scope": "invented-site",
        "day": 8,
        "status": "observed",
        "identity_channel": "488",
        "coordinate_space": "registered" if registered else "native",
        "original": {
            "id": "invented-original",
            "frame_id": "invented-original-frame",
            "acquisition_id": "invented-acquisition",
            "sha256": sha(b"invented raw container"),
            "shape_yx": shape,
            "selector": "series=NA;scene=NA;position=7;t=0;z=1;c=1",
        },
        "registered": None,
        "transform": None,
        "registration_qc": "pass" if registered else "missing",
        "calibration": {"status": "unknown", "receipt_sha256": None},
        "plane": plane_lock(payload),
        "segmentation": {},
    }
    if registered:
        request["registered"] = {
            "id": "invented-registered",
            "frame_id": "invented-registered-frame",
            "sha256": sha(b"invented CYX container"),
            "shape_yx": shape[:],
            "selector": REGISTERED_SELECTOR,
        }
        request["transform"] = {
            "schema_version": "tmem.spatial_transform.v1",
            "source_frame": request["original"]["frame_id"],
            "destination_frame": request["registered"]["frame_id"],
            "source_image_ids": [request["original"]["id"]],
            "destination_image_ids": [request["registered"]["id"]],
            "source_shape_yx": shape[:],
            "destination_shape_yx": shape[:],
            "convention": "COLUMN_HOMOGENEOUS_XY",
            "units": "pixels",
            "matrix": [[1, 0, 3.125], [0, 1, -1.75], [0, 0, 1]],
            "evidence": "invented QC",
            "assurance": "INVENTED_TEST_ONLY",
        }
    return request, payload


@pytest.mark.parametrize("registered", [False, True])
def test_full_roster_has_stable_ids_and_no_coordinate_remap(registered):
    request, payload = roster_request(registered=registered)
    result, labels = roster.build_observation(request, payload)
    replay, replay_labels = roster.build_observation(copy.deepcopy(request), payload)
    assert result == replay
    assert np.array_equal(labels, replay_labels)
    assert result["population_status"] == "OBSERVED"
    assert result["scientific_accuracy"] == "NOT_EVALUATED"
    assert result["segmentation"]["label_array_sha256"] == segmentation_array_sha256(labels)
    assert result["segmentation"]["retained_count"] == 2
    assert not result["coordinate_remap_applied"] and not result["independent_roster_attested"]
    rows = result["detections"]
    assert len({row["detection_uid"] for row in rows}) == 2
    assert {row["label"] for row in rows} == set(np.unique(labels)) - {0}
    assert [r["centroid_yx"] for r in rows] == [[9.5, 10.5], [30.0, 35.0]]
    assert all(r["area_px"] == int(np.count_nonzero(labels == r["label"])) for r in rows)
    assert [r["bbox_yxyx"] for r in rows] == [[5, 6, 15, 16], [25, 30, 36, 41]]
    frame = request["registered" if registered else "original"]
    assert {row["frame_id"] for row in rows} == {frame["frame_id"]}
    if registered:
        draft = result["registered_draft"]
        assert draft["complete"] is False and draft["receipt_ref"] is None
        assert draft["registered_sha256"] == frame["sha256"]
        assert [(r["x_px"], r["y_px"]) for r in draft["detections"]] == [
            (10.5, 9.5), (35.0, 30.0),
        ]
        assert {r["channel"] for r in draft["detections"]} == {"488"}
    else:
        assert result["registered_draft"] is None


def test_observed_empty_is_not_missing_or_failed():
    request, payload = roster_request("empty")
    empty, mask = roster.build_observation(request, payload)
    assert empty["population_status"] == "OBSERVED_EMPTY"
    assert empty["segmentation"]["retained_count"] == 0
    assert mask.shape == (48, 56) and not mask.any()

    for status, qc in (("missing", "missing"), ("failed", "fail")):
        absent = dict(
            request,
            fixture=None,
            status=status,
            registration_qc=qc,
            plane=None,
            original=None if status == "missing" else request["original"],
        )
        result, mask = roster.build_observation(absent)
        assert result["population_status"] == status.upper()
        assert result["detections"] == [] and result["segmentation"] is None
        assert result["registered_draft"] is None and mask is None
        with pytest.raises(roster.RosterError, match="cannot claim a measured plane"):
            roster.build_observation(absent, payload)


def test_uncertain_border_rows_are_retained_and_flagged():
    request, _ = roster_request(registered=True)
    plane = np.zeros((48, 56), dtype=np.uint16)
    plane[:5, 8:17] = 123
    buffer = io.BytesIO()
    np.save(buffer, plane, allow_pickle=False)
    payload = buffer.getvalue()
    request.update(
        evidence_type="SOURCE_BOUND_488",
        fixture=None,
        registration_qc="unclear",
        plane=plane_lock(payload),
        segmentation={"closing_radius_px": 0, "gaussian_sigma_px": 0, "exclude_border": False},
    )
    result, _ = roster.build_observation(request, payload)
    row, = result["detections"]
    assert row["area_px"] == 45 and row["bbox_yxyx"] == [0, 8, 5, 17]
    assert row["qc"] == "unclear" and set(row["flags"]) == {
        "touches_border", "registration_unclear",
    }
    assert result["segmentation"]["exclusion_counts"]["border"] == 0
    assert result["registered_draft"]["detections"][0]["qc"] == "unclear"


@pytest.mark.parametrize(
    ("parent", "field", "value", "error"),
    [
        (None, "identity_channel", "561", "structural identity channel"),
        ("original", "acquisition_id", "", "Acquisition identity"),
        ("original", "selector", "c=2", "indexed selector"),
        ("calibration", "status", "applied", "calibration disposition"),
        ("plane", "file_sha256", "0" * 64, "file SHA-256 mismatch"),
        ("plane", "array_sha256", "0" * 64, "array SHA-256 mismatch"),
        ("transform", "destination_frame", "other-frame", "exact original and registered"),
        ("registered", "shape_yx", [46, 55], "exact original and registered"),
        ("registered", "selector", "series=NA;scene=NA;position=NA;t=NA;z=NA;c=1", "uncropped 488"),
        ("segmentation", "backend", "cellpose_sam", "existing baseline"),
    ],
)
def test_rejects_mismatched_structural_input(parent, field, value, error):
    request, payload = roster_request(registered=True)
    target = request if parent is None else request[parent]
    target[field] = value
    with pytest.raises(roster.RosterError, match=error):
        roster.build_observation(request, payload)


@pytest.mark.parametrize(
    "bad_plane",
    [
        np.zeros((1, 48, 56), dtype=np.uint16),
        np.zeros((48, 56), dtype=np.complex64),
        np.asfortranarray(np.zeros((48, 56), dtype=np.uint16)),
    ],
    ids=["CYX-not-YX", "complex", "noncanonical-layout"],
)
def test_source_bound_interface_still_enforces_yx_dtype_and_layout(bad_plane):
    request, _ = roster_request()
    buffer = io.BytesIO()
    np.save(buffer, bad_plane, allow_pickle=False)
    payload = buffer.getvalue()
    request.update(evidence_type="SOURCE_BOUND_488", fixture=None, plane=plane_lock(payload))
    with pytest.raises(roster.RosterError, match="contiguous numeric YX"):
        roster.build_observation(request, payload)


def test_installed_cli_fixture_only_with_exact_request_and_private_destination(tmp_path):
    request, _ = roster_request()
    input_path = tmp_path / "request.json"
    output = tmp_path / "out"
    args = [
        "researcher", "export-roster", "--request", str(input_path), "--out", str(output),
    ]
    input_path.write_text(json.dumps(request), encoding="utf-8")
    runner = CliRunner()
    denied = runner.invoke(main, [*args, "--expected-request-sha256", "0" * 64])
    assert denied.exit_code == 1 and not output.exists()
    for source_bound in (True, False):
        variant = dict(request)
        if source_bound:
            variant.update(evidence_type="SOURCE_BOUND_488", fixture=None)
        input_path.write_text(json.dumps(variant), encoding="utf-8")
        digest = sha(input_path.read_bytes())
        result = runner.invoke(main, [*args, "--expected-request-sha256", digest])
        if source_bound:
            assert result.exit_code == 1 and "generated-fixture-only" in result.output
            assert not output.exists()
        else:
            assert result.exit_code == 0, result.output
    manifest_path, labels_path = output / "nuclear_roster.json", output / "labels.npy"
    manifest = json.loads(manifest_path.read_bytes())
    assert manifest["request_sha256"] == digest
    assert manifest["segmentation"]["labels_file_sha256"] == sha(labels_path.read_bytes())
    assert all(p.stat().st_mode & 0o077 == 0 for p in (output, manifest_path, labels_path))
    content = manifest_path.read_bytes()
    again = runner.invoke(main, [*args, "--expected-request-sha256", digest])
    assert again.exit_code != 0 and manifest_path.read_bytes() == content


@pytest.mark.parametrize("git_marker", ["directory", "worktree-file", "dangling-link"])
def test_wheel_roster_refuses_absolute_output_in_another_checkout(
    tmp_path, monkeypatch, git_marker
):
    package = tmp_path / "venv/lib/site-packages/tmem_align"
    package.mkdir(parents=True)
    monkeypatch.setattr(source_context, "PACKAGE", package)
    monkeypatch.setattr(researcher, "PACKAGE", package)
    monkeypatch.setattr(researcher, "ROOT", package)
    monkeypatch.chdir(tmp_path)
    assert source_context.source_root(required=False) is None

    checkout = tmp_path / "another-project"
    nested = checkout / "unrelated/subfolder"
    nested.mkdir(parents=True)
    marker = checkout / ".git"
    if git_marker == "directory":
        marker.mkdir()
    elif git_marker == "worktree-file":
        marker.write_text("gitdir: /invented/repository/worktrees/test\n", encoding="utf-8")
    else:
        marker.symlink_to(checkout / "unavailable-git-directory")
    before = sorted(checkout.rglob("*"))

    request, _ = roster_request()
    payload = json.dumps(request).encode()
    input_path = tmp_path / "external-request.json"
    input_path.write_bytes(payload)
    args = [
        "researcher", "export-roster", "--request", str(input_path),
        "--expected-request-sha256", sha(payload), "--out",
    ]
    runner = CliRunner()
    denied_output = nested / "fixture-output"
    denied = runner.invoke(main, [*args, str(denied_output)])
    assert denied.exit_code != 0, denied.output
    assert "new private output" in denied.output.lower() and str(checkout) not in denied.output
    assert not denied_output.exists() and sorted(checkout.rglob("*")) == before

    external_output = tmp_path / "private-output"
    allowed = runner.invoke(main, [*args, str(external_output)])
    assert allowed.exit_code == 0, allowed.output
    assert {path.name for path in external_output.iterdir()} == {
        "labels.npy", "nuclear_roster.json",
    }
    assert input_path.read_bytes() == payload and sorted(checkout.rglob("*")) == before


def test_explicit_frozen_reference_bytes_not_cwd_or_supplied_diagnostics(tmp_path, monkeypatch):
    for relative in (*source_context.PINNED, *source_context._LEGACY_FILES.values(),
                     "src/tmem_align/well_workflows/anchored.py"):
        dest = tmp_path / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((ROOT / relative).read_bytes())
    sentinel = "src/tmem_align/audit_v1/phase6_benchmark.py"
    (tmp_path / sentinel).write_text("not the executing package", encoding="utf-8")
    original_package = source_context.PACKAGE
    monkeypatch.setattr(source_context, "PACKAGE", tmp_path / "site-packages/tmem_align")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(source_context.SourceReferenceError, match="Supply --source-root"):
        sparse_tracking_benchmark.baseline_snapshot()
    with source_context.reference_source(tmp_path):
        snapshot = sparse_tracking_benchmark.baseline_snapshot()
        assert snapshot["method"].endswith("_SOURCE_SNAPSHOT_ONLY")
        actual = original_package / "audit_v1/phase6_benchmark.py"
        assert phase6_benchmark.implementation()[sentinel] == sha(actual.read_bytes())
        frozen = tmp_path / "configs/unified_tmem_frozen.json"
        content = frozen.read_bytes()
        frozen.write_bytes(content + b" ")
        with pytest.raises(source_context.SourceReferenceError, match="bytes do not match"):
            sparse_tracking_benchmark.baseline_snapshot()
        frozen.unlink()
        frozen.symlink_to(ROOT / "configs/unified_tmem_frozen.json")
        with pytest.raises(source_context.SourceReferenceError, match="without symbolic links"):
            sparse_tracking_benchmark.baseline_snapshot()


def test_frozen_reference_profiles_do_not_mix_writers_or_accept_damaged_archives(tmp_path):
    pilot = "scripts/run_260213_longitudinal_pilot.py"
    registration = "src/tmem_align/register.py"
    moved = "src/tmem_align/well_workflows/anchored.py"
    archive = {pilot: "docs/reference_source/36cc9830/pilot.py.txt",
               registration: "docs/reference_source/36cc9830/register.py.txt"}
    for logical, saved in archive.items():
        dest = tmp_path / logical
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((ROOT / saved).read_bytes())
    with source_context.reference_source(tmp_path):
        for logical in archive:
            assert sha(source_context.frozen_source_bytes(logical)) == source_context.PINNED[logical]
        (tmp_path / pilot).write_bytes((ROOT / pilot).read_bytes())
        with pytest.raises(source_context.SourceReferenceError):
            source_context.frozen_source_bytes(registration)
        for name in (registration, moved, *archive.values()):
            dest = tmp_path / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((ROOT / name).read_bytes())
        assert sha(source_context.frozen_source_bytes(registration)) == source_context.PINNED[registration]
        for name in (moved, archive[pilot], pilot):
            dest = tmp_path / name
            original = dest.read_bytes()
            dest.write_bytes(original + b"# changed")
            with pytest.raises(source_context.SourceReferenceError):
                source_context.frozen_source_bytes(pilot)
            dest.write_bytes(original)


@pytest.mark.parametrize("logical,archived", [
    ("src/tmem_align/register.py", "docs/reference_source/36cc9830/register.py.txt"),
    ("scripts/run_260213_longitudinal_pilot.py", "docs/reference_source/36cc9830/pilot.py.txt"),
])
def test_selected_historical_reference_retains_its_original_scope(tmp_path, logical, archived):
    target = tmp_path / logical
    target.parent.mkdir(parents=True)
    target.write_bytes((ROOT / archived).read_bytes())
    with source_context.reference_source(tmp_path):
        assert sha(source_context.frozen_source_bytes(logical)) == source_context.PINNED[logical]
        target.write_bytes((ROOT / logical).read_bytes())
        with pytest.raises(source_context.SourceReferenceError):
            source_context.frozen_source_bytes(logical)
