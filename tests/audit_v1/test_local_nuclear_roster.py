"""Generated-only end-to-end tests of the clearance-bound local 488 CLI."""

import hashlib
import io
import json
import os

import numpy as np
import pytest
from click.testing import CliRunner

from tmem_align.cli import main
from tmem_align.native import local_roster, roster
from tmem_align.native.segmentation import segmentation_array_sha256


def sha(data):
    return hashlib.sha256(data).hexdigest()


def npy(array):
    buffer = io.BytesIO()
    np.save(buffer, array, allow_pickle=False)
    return buffer.getvalue()


def generated(directory, *, registered=False, status="observed", empty=False):
    """Independent invented plane and approval-format declarations, not pilot data."""
    directory = directory.resolve()
    root = directory / "input"
    root.mkdir()
    shape = [42, 52]
    plane = np.zeros(shape, dtype=np.uint16)
    if not empty:
        plane[4:10, 9:17] = 100
        plane[25:34, 34:45] = 150
        plane[20, 19] = 100  # Deliberately fails the size gate.
    files = {"original": None, "registered": None, "plane": None, "calibration_receipt": None}

    def write(role, name, payload):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        files[role] = {"path": name, "size_bytes": len(payload)}
        return sha(payload)

    observed = status == "observed"
    original_bytes = b"Invented opaque stand-in, not a decoded ND2.\n"
    plane_bytes = npy(plane)
    original_sha = write("original", "frames/invented.nd2", original_bytes) if observed else sha(original_bytes)
    request = {
        "schema_version": "tmem.nuclear_roster_request.v1",
        "evidence_type": "SOURCE_BOUND_488",
        "fixture": None,
        "well": "A01",
        "site_or_scope": "invented-site",
        "day": 8,
        "status": status,
        "identity_channel": "488",
        "coordinate_space": "registered" if registered else "native",
        "original": {
            "id": "invented-original",
            "frame_id": "invented-native-frame",
            "acquisition_id": "invented-acquisition",
            "sha256": original_sha,
            "shape_yx": shape,
            "selector": "series=NA;scene=NA;position=4;t=0;z=1;c=3",
        } if status != "missing" else None,
        "registered": None,
        "transform": None,
        "registration_qc": "fail" if status == "failed" else ("pass" if registered else "missing"),
        "calibration": {"status": "not_applied", "receipt_sha256": None},
        "plane": {
            "file_sha256": write("plane", "planes/invented.npy", plane_bytes),
            "array_sha256": segmentation_array_sha256(plane),
        } if observed else None,
        "segmentation": {"gaussian_sigma_px": 0, "threshold_method": "absolute", "threshold": 10},
    }
    if registered:
        request["registered"] = {
            "id": "invented-registered",
            "frame_id": "invented-registered-frame",
            "sha256": write("registered", "frames/invented-registered.npy.gz", b"Invented opaque derivative."),
            "shape_yx": shape[:],
            "selector": "series=NA;scene=NA;position=NA;t=NA;z=NA;c=2",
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
            "matrix": [[1, 0, 2.5], [0, 1, -1.25], [0, 0, 1]],
            "evidence": "invented-exact-translation",
            "assurance": "INVENTED_TEST_ONLY",
        }
        request["calibration"] = {
            "status": "applied",
            "receipt_sha256": write("calibration_receipt", "calibration/invented.json", b'{"invented":true}'),
        }
    producer = {
        "schema_version": "tmem.local_488_roster_producer.v1",
        "producer_ref": "invented-producer",
        "original_488_index": 3 if observed else None,
        "files": files,
    }
    return request, producer, root


def declare(directory, request, producer, *, raw_request=None, **approval_fields):
    """Bind bytes independently of the CLI; the returned digest simulates the external lock."""
    request_path = directory / "request.json"
    producer_path = directory / "producer.json"
    clearance_path = directory / "clearance.json"
    request_payload = json.dumps(request).encode() if raw_request is None else raw_request
    producer_payload = json.dumps({"request_sha256": sha(request_payload), **producer}).encode()
    approval = {
        "schema_version": "tmem.local_488_roster_clearance.v1",
        "purpose": "LOCAL_488_NUCLEAR_ROSTER_ONLY",
        "decision": "APPROVED",
        "authority_ref": "invented-custodian",
        "request_sha256": sha(request_payload),
        "producer_receipt_sha256": sha(producer_payload),
        **approval_fields,
    }
    approval_payload = json.dumps(approval).encode()
    request_path.write_bytes(request_payload)
    producer_path.write_bytes(producer_payload)
    clearance_path.write_bytes(approval_payload)
    return [
        "researcher", "export-local-roster",
        "--request", str(request_path), "--producer-receipt", str(producer_path),
        "--clearance", str(clearance_path), "--expected-clearance-sha256", sha(approval_payload),
    ]


def call(directory, args, *, data_root=None, out=None):
    flags = ["--data-root", str(data_root)] if data_root is not None else []
    return CliRunner().invoke(main, [*args, *flags, "--out", str(out or directory / "out")])


@pytest.mark.parametrize("registered", [False, True], ids=["native", "uncropped-registered"])
def test_local_cli_retains_entire_bound_population(tmp_path, registered):
    request, producer, data_root = generated(tmp_path, registered=registered)
    args = declare(tmp_path, request, producer)
    inputs = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    result = call(tmp_path, args, data_root=data_root)
    assert result.exit_code == 0, result.output
    assert "BOUND_LOCAL_BYTES: OBSERVED" in result.output and str(tmp_path) not in result.output
    out = tmp_path / "out"
    assert {p.name for p in out.iterdir()} == {"labels.npy", "nuclear_roster.json"}
    labels_path = out / "labels.npy"
    report_path = out / "nuclear_roster.json"
    report_bytes = report_path.read_bytes()
    report = json.loads(report_bytes)
    labels = np.load(labels_path, allow_pickle=False)
    assert (labels.shape, labels.dtype.kind) == ((42, 52), "u")
    assert report["observation"] == request
    assert report["request_sha256"] == sha(inputs[tmp_path / "request.json"])
    assert report["scientific_accuracy"] == "NOT_EVALUATED"
    assert report["independent_roster_attested"] is False
    assert report["coordinate_remap_applied"] is False
    assert report["local_ingress"]["schema_version"] == "tmem.local_488_roster_ingress.v1"
    assert report["local_ingress"]["producer_receipt_sha256"] == sha(inputs[tmp_path / "producer.json"])
    assert report["local_ingress"]["clearance_sha256"] == args[-1]
    assert report["local_ingress"]["independent_extraction_verified"] is False
    assert report["local_ingress"]["authority_authenticated_by_software"] is False
    assert report["local_ingress"]["verified_files"] == {
        role: {"sha256": sha(inputs[data_root / f["path"]]), "size_bytes": f["size_bytes"]}
        for role, f in producer["files"].items() if f is not None
    }
    segmentation = report["segmentation"]
    assert segmentation["label_array_sha256"] == segmentation_array_sha256(labels)
    assert segmentation["labels_file_sha256"] == sha(labels_path.read_bytes())
    assert segmentation["retained_count"] == 2 and segmentation["pre_filter_count"] == 3
    assert segmentation["exclusion_counts"] == {"border": 0, "large": 0, "small": 1}
    detections = report["detections"]
    assert {row["label"] for row in detections} == set(np.unique(labels)) - {0}
    assert len({row["detection_uid"] for row in detections}) == 2
    assert [row["centroid_yx"] for row in detections] == [[6.5, 12.5], [29.0, 39.0]]
    assert [row["bbox_yxyx"] for row in detections] == [[4, 9, 10, 17], [25, 34, 34, 45]]
    frame = request["registered" if registered else "original"]["frame_id"]
    assert {row["frame_id"] for row in detections} == {frame}
    if registered:
        draft = report["registered_draft"]
        assert draft["complete"] is False and draft["receipt_ref"] is None
        assert [(r["x_px"], r["y_px"]) for r in draft["detections"]] == [(12.5, 6.5), (39.0, 29.0)]
    else:
        assert report["registered_draft"] is None
    assert all(p.stat().st_mode & 0o077 == 0 for p in (out, labels_path, report_path))
    locators = [f["path"] for f in producer["files"].values() if f is not None]
    assert not any(s.encode() in report_bytes for s in [str(tmp_path), *locators, "invented-custodian"])
    replay = tmp_path / "replay"
    assert call(tmp_path, args, data_root=data_root, out=replay).exit_code == 0
    assert (replay / report_path.name).read_bytes() == report_bytes
    assert (replay / labels_path.name).read_bytes() == labels_path.read_bytes()
    assert call(tmp_path, args, data_root=data_root).exit_code != 0
    assert report_path.read_bytes() == report_bytes
    assert inputs == {p: p.read_bytes() for p in inputs}


def forbid_pixel_access(monkeypatch):
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError("opened or segmented an image before the gate")

    monkeypatch.setattr(local_roster, "_read_role", forbidden)
    monkeypatch.setattr(roster, "segment_nuclei", forbidden)
    return calls


@pytest.mark.parametrize("status", ["missing", "failed"])
def test_metadata_only_preserves_absence_without_image_reads(tmp_path, monkeypatch, status):
    request, producer, data_root = generated(tmp_path, status=status)
    args = declare(tmp_path, request, producer)
    calls = forbid_pixel_access(monkeypatch)
    assert call(tmp_path, args, data_root=data_root).exit_code != 0
    assert not (tmp_path / "out").exists()
    result = call(tmp_path, args)
    assert result.exit_code == 0, result.output
    assert f"METADATA_ONLY_DECLARATION: {status.upper()}" in result.output
    out = tmp_path / "out"
    assert {p.name for p in out.iterdir()} == {"nuclear_roster.json"}
    report = json.loads((out / "nuclear_roster.json").read_bytes())
    assert report["population_status"] == status.upper()
    assert report["observation"] == request
    assert report["segmentation"] is None and report["detections"] == []
    assert report["local_ingress"]["verified_files"] == {}
    assert not calls


@pytest.mark.parametrize("field", ["physical-site", "source-id", "segmentation-setting"])
def test_metadata_only_refuses_private_locators_without_output(tmp_path, monkeypatch, field):
    request, producer, _ = generated(tmp_path, status="failed")
    locator = str(tmp_path / "invented-private-locator")
    if field == "physical-site":
        request["site_or_scope"] = locator
    elif field == "source-id":
        request["original"]["id"] = locator
    else:
        request["segmentation"]["threshold_method"] = locator
    calls = forbid_pixel_access(monkeypatch)
    result = call(tmp_path, declare(tmp_path, request, producer))
    assert result.exit_code == 1 and "Error:" in result.output, result.output
    assert locator not in result.output and not (tmp_path / "out").exists() and not calls


def test_observed_empty_preserves_bound_zero_mask(tmp_path):
    request, producer, data_root = generated(tmp_path, empty=True)
    result = call(tmp_path, declare(tmp_path, request, producer), data_root=data_root)
    assert result.exit_code == 0, result.output
    out = tmp_path / "out"
    report = json.loads((out / "nuclear_roster.json").read_bytes())
    labels = np.load(out / "labels.npy", allow_pickle=False)
    assert report["population_status"] == "OBSERVED_EMPTY"
    assert report["segmentation"]["retained_count"] == 0
    assert report["segmentation"]["label_array_sha256"] == segmentation_array_sha256(labels)
    assert labels.shape == (42, 52) and not labels.any()


@pytest.mark.parametrize("defect", [
    "no-clearance", "clearance-digest", "decision", "purpose", "request-digest", "producer-digest",
    "producer-request", "original-index", "boolean-index", "channel-561", "fixture",
    "frame", "extra-role", "duplicate-key", "nonfinite", "metadata-cap",
    "invalid-plane-lock", "declared-cap", "parent-traversal", "absolute-path",
    "no-root", "inside-root", "checkout", "existing-output", "linked-output", "missing-output-parent",
    "invalid-threshold-mode", "invalid-size-setting", "output-file", "request-directory",
    "locator-transform", "blank-data-root",
])
def test_refuses_bad_metadata_or_output_before_pixel_access(tmp_path, monkeypatch, defect):
    request, producer, data_root = generated(tmp_path, registered=True)
    clearance, raw_request, out = {}, None, tmp_path / "out"
    if defect == "decision":
        clearance["decision"] = "DENIED"
    elif defect == "purpose":
        clearance["purpose"] = "A_DIFFERENT_APPROVED_PURPOSE"
    elif defect in ("request-digest", "producer-digest"):
        clearance["request_sha256" if defect == "request-digest" else "producer_receipt_sha256"] = "0" * 64
    elif defect == "producer-request":
        producer["request_sha256"] = "0" * 64
    elif defect in ("original-index", "boolean-index"):
        producer["original_488_index"] = True if defect == "boolean-index" else 4
    elif defect == "channel-561":
        request["identity_channel"] = "561"
    elif defect == "fixture":
        request.update(evidence_type="SOFTWARE_FIXTURE_ONLY", fixture="two_nuclei")
    elif defect == "frame":
        request["transform"]["destination_frame"] = "unrelated-invented-frame"
    elif defect == "locator-transform":
        request["transform"]["evidence"] = "https://example.invalid/invented-private-receipt"
    elif defect == "extra-role":
        producer["files"]["unrecognized"] = None
    elif defect == "duplicate-key":
        raw_request = b'{"well":"B01",' + json.dumps(request).encode()[1:]
    elif defect == "nonfinite":
        request["segmentation"]["threshold"] = float("inf")
    elif defect == "invalid-threshold-mode":
        request["segmentation"]["threshold_method"] = "invented-invalid"
    elif defect == "invalid-size-setting":
        request["segmentation"]["min_area_px"] = "not numeric"
    elif defect == "metadata-cap":
        raw_request = json.dumps(request).encode() + b" " * 65_536
    elif defect == "invalid-plane-lock":
        request["plane"]["array_sha256"] = "not a digest"
    elif defect == "declared-cap":
        producer["files"]["original"]["size_bytes"] = 8 * 1024**3 + 1
    elif defect in ("parent-traversal", "absolute-path"):
        producer["files"]["original"]["path"] = (
            "../invented.nd2" if defect == "parent-traversal" else "/invented.nd2"
        )
    elif defect == "no-root":
        data_root = None
    elif defect == "blank-data-root":
        monkeypatch.chdir(data_root)
        data_root = ""
    elif defect == "inside-root":
        out = data_root / "out"
    elif defect == "checkout":
        checkout = tmp_path / "another-checkout"
        checkout.mkdir()
        (checkout / ".git").touch()
        out = checkout / "out"
    elif defect == "existing-output":
        out.mkdir()
        (out / "sentinel").write_bytes(b"preserve this")
    elif defect == "output-file":
        out.write_bytes(b"preserve this file")
    elif defect == "linked-output":
        out.symlink_to(tmp_path / "no-destination", target_is_directory=True)
    elif defect == "missing-output-parent":
        out = tmp_path / "absent" / "out"
    args = declare(tmp_path, request, producer, raw_request=raw_request, **clearance)
    if defect == "request-directory":
        sentinel = tmp_path / "folder.json"
        sentinel.mkdir()
        (sentinel / "sentinel").write_bytes(b"preserve this directory")
        args[args.index("--request") + 1] = str(sentinel)
    if defect == "no-clearance":
        (tmp_path / "clearance.json").unlink()
    elif defect == "clearance-digest":
        args[-1] = "0" * 64
    calls = forbid_pixel_access(monkeypatch)
    result = call(tmp_path, args, data_root=data_root, out=out)
    assert result.exit_code == 1 and "Error:" in result.output, result.output
    assert not calls
    assert str(tmp_path) not in result.output and "invented-registered" not in result.output
    assert "example.invalid" not in result.output
    assert not (out / "nuclear_roster.json").exists()
    if defect == "existing-output":
        assert (out / "sentinel").read_bytes() == b"preserve this"
    elif defect == "output-file":
        assert out.read_bytes() == b"preserve this file"
    else:
        assert not out.exists()
    if defect == "request-directory":
        assert (sentinel / "sentinel").read_bytes() == b"preserve this directory"


@pytest.mark.parametrize(("role", "defect"), [
    ("original", "digest"), ("registered", "digest"), ("calibration_receipt", "digest"),
    ("plane", "digest"), ("plane", "array-digest"), ("plane", "size"),
    ("plane", "linked-leaf"), ("plane", "linked-parent"), ("plane", "nonregular"),
    ("plane", "absent"), ("plane", "wrong-axis"), ("plane", "fortran"),
])
def test_refuses_bad_local_bytes_without_writing(tmp_path, role, defect):
    request, producer, data_root = generated(tmp_path, registered=True)
    path = data_root / producer["files"][role]["path"]
    if defect == "digest":
        payload = path.read_bytes()
        path.write_bytes(bytes([payload[0] ^ 1]) + payload[1:])
    elif defect == "array-digest":
        request["plane"]["array_sha256"] = "0" * 64
    elif defect == "size":
        producer["files"][role]["size_bytes"] += 1
    elif defect == "linked-leaf":
        target = tmp_path / "same-bytes.npy"
        path.rename(target)
        path.symlink_to(target)
    elif defect == "linked-parent":
        target = tmp_path / "same-files"
        path.parent.rename(target)
        path.parent.symlink_to(target, target_is_directory=True)
    elif defect == "nonregular":
        path.unlink()
        os.mkfifo(path)
    elif defect == "absent":
        path.unlink()
    else:
        plane = np.zeros((1, 42, 52), dtype=np.uint16) if defect == "wrong-axis" else np.zeros(
            (42, 52), dtype=np.uint16, order="F",
        )
        payload = npy(plane)
        path.write_bytes(payload)
        producer["files"][role]["size_bytes"] = len(payload)
        request["plane"] = {"file_sha256": sha(payload), "array_sha256": segmentation_array_sha256(plane)}
    result = call(tmp_path, declare(tmp_path, request, producer), data_root=data_root)
    assert result.exit_code == 1 and "Error:" in result.output, result.output
    assert str(tmp_path) not in result.output and not (tmp_path / "out").exists()


def test_interruption_does_not_publish_complete_manifest(tmp_path, monkeypatch):
    request, producer, data_root = generated(tmp_path)
    args = declare(tmp_path, request, producer)
    write = local_roster._write

    def fail_after_mask(directory, name, payload):
        if name != "labels.npy":
            raise OSError("invented interrupted write")
        write(directory, name, payload)

    monkeypatch.setattr(local_roster, "_write", fail_after_mask)
    result = call(tmp_path, args, data_root=data_root)
    assert result.exit_code == 1
    out = tmp_path / "out"
    assert (out / "labels.npy").is_file() and not (out / "nuclear_roster.json").exists()
    monkeypatch.setattr(local_roster, "_write", write)
    assert call(tmp_path, args, data_root=data_root).exit_code == 1
    recovered = call(tmp_path, args, data_root=data_root, out=tmp_path / "fresh-out")
    assert recovered.exit_code == 0, recovered.output
