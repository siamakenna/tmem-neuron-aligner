"""Invented acquisitions; the real lazy selector, authorization, and roster execute."""

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import dask.array as da
import numpy as np
import pytest
from click.testing import CliRunner

from tmem_align import nd2_tools
from tmem_align.cli import main
from tmem_align.native import local_roster, roster
from tmem_align.native import nd2_roster_producer as producer
from tmem_align.native.segmentation import segmentation_array_sha256


def dump(path, value):
    raw = json.dumps(value, sort_keys=True).encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def scope(tmp_path):
    tmp_path = tmp_path.resolve()
    root = tmp_path / "root"
    original = root / "originals" / "invented.nd2"
    original.parent.mkdir(parents=True)
    (root / "work").mkdir()
    raw = b"Invented nonvendor source for the generated reader\n"
    original.write_bytes(raw)
    bundle = root / "work" / "extraction"
    selection = {
        "schema_version": producer.SELECTION_SCHEMA, "well": "A01",
        "site_or_scope": "invented-field", "day": 12, "producer_ref": "invented-producer",
        "site_evidence_ref": "invented-site-evidence",
        "channel_mapping_evidence_ref": "invented-channel-evidence",
        "support": producer.SUPPORT,
        "original": {"path": "originals/invented.nd2", "size_bytes": len(raw),
                     "id": "invented-source", "frame_id": "invented-native-frame",
                     "acquisition_id": "invented-acquisition", "sha256": roster._sha(raw)},
        "indices": {"position": 1, "time": 0, "z": 2},
        "header": {"axis_order": list("TPCZYX"),
                   "sizes": dict(zip("TPCZYX", (2, 2, 3, 3, 32, 36), strict=True)),
                   "dtype": "uint16", "channel_names": ["red", "green", "violet"],
                   "is_rgb": False},
        "channel_map": {"405": "violet", "561": "red", "488": "green"},
        "segmentation": {"gaussian_sigma_px": 0, "threshold_method": "absolute",
                         "threshold": 10, "min_area_px": 5, "deblend": False},
    }
    return SimpleNamespace(base=tmp_path, root=root, original=original,
                           bundle=bundle, selection=selection)


def extraction_args(case, **clearance_overrides):
    selection = case.base / "selection.json"
    clearance = case.base / "extraction-clearance.json"
    digest = dump(selection, case.selection)
    lock = dump(clearance, {
        "schema_version": producer.CLEARANCE_SCHEMA, "purpose": producer.PURPOSE,
        "decision": "APPROVED", "authority_ref": "invented-extraction-custodian",
        "selection_sha256": digest, **clearance_overrides,
    })
    return ["--selection", str(selection), "--extraction-clearance", str(clearance),
            "--expected-extraction-clearance-sha256", lock, "--data-root", str(case.root)]


def run(command, args, option, value, *, entry=main):
    return CliRunner().invoke(entry, ["researcher", command, *args, option, str(value)])


def install_decoder(set_attr, case, *, mode="normal"):
    """Record the exact array chosen; no proprietary ND2 file is synthesized."""
    header = case.selection["header"]
    axis_order = header["axis_order"]
    sizes = {name: header["sizes"][name] for name in axis_order}
    pixels = np.empty(tuple(sizes.values()), dtype=np.uint16)
    ndim = len(sizes) - 2
    for count, index in enumerate(np.ndindex(*pixels.shape[:ndim])):
        pixels[index] = 20 + count
    idx = case.selection["indices"]
    coordinates = {"P": idx["position"], "T": idx["time"], "Z": idx["z"],
                   "C": header["channel_names"].index(case.selection["channel_map"]["488"])}
    selection = tuple(coordinates[axis] for axis in axis_order if axis not in "YX")
    expected = pixels[selection]
    expected[:] = 0 if mode == "all-zero" else 3
    if mode == "dense":
        for y in range(3, 80, 10):
            for x in range(4, 80, 10):
                expected[y:y + 4, x:x + 4] = 200
    elif mode not in ("all-zero", "background"):
        expected[4:8, 6:10] = 200
        expected[19:24, 25:30] = 125
    trace = []

    class InventedReader:
        dtype = pixels.dtype
        is_rgb = False

        def __init__(self, fd):
            assert isinstance(fd.name, int)
            assert os.path.samestat(os.fstat(fd.fileno()), case.original.stat())
            assert fd.tell() == 0
            self.sizes = sizes
            types = {"T": "TimeLoop", "P": "XYPosLoop", "Z": "ZStackLoop"}
            self.experiment = [SimpleNamespace(type=types[axis], count=count)
                               for axis, count in sizes.items() if axis in types]
            self.attributes = SimpleNamespace(sequenceCount=int(np.prod(pixels.shape[:ndim]) // sizes["C"]))
            if mode == "collapsed-loops":
                self.experiment.insert(0, SimpleNamespace(type="NETimeLoop", count=3))
                self.attributes.sequenceCount *= 3
            elif mode == "unsupported-loop":
                self.experiment.insert(0, SimpleNamespace(type="CustomLoop", count=1))
            elif mode == "wrong-loop-count":
                self.experiment[0].count += 1
            elif mode == "wrong-loop-order":
                self.experiment[0:2] = self.experiment[1::-1]
            elif mode == "wrong-sequence-count":
                self.attributes.sequenceCount += 1
            names = list(header["channel_names"])
            if mode == "header-drift":
                names.reverse()
            self.metadata = SimpleNamespace(channels=[
                SimpleNamespace(channel=SimpleNamespace(name=name)) for name in names
            ])
            trace.append("header")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def to_dask(self, *, wrapper):
            assert wrapper is False
            trace.append("lazy")
            if mode == "modify-original":
                with case.original.open("ab") as handle:
                    handle.write(b"stale")
            shape = pixels.shape
            return da.from_array(pixels, chunks=(1,) * ndim + shape[-2:])

        def voxel_size(self):
            return SimpleNamespace(x=0.2, y=0.3)

    set_attr(nd2_tools, "_require_nd2", lambda: SimpleNamespace(ND2File=InventedReader))
    return expected.copy(), trace


def roster_args(case):
    request, receipt = (case.bundle / key for key in ("request.json", "producer.json"))
    clearance = case.base / "roster-clearance.json"
    lock = dump(clearance, {
        "schema_version": local_roster.CLEARANCE_SCHEMA, "purpose": local_roster.PURPOSE,
        "decision": "APPROVED", "authority_ref": "invented-roster-custodian",
        "request_sha256": roster._sha(request.read_bytes()),
        "producer_receipt_sha256": roster._sha(receipt.read_bytes()),
    })
    return ["--request", str(request), "--producer-receipt", str(receipt),
            "--clearance", str(clearance), "--expected-clearance-sha256", lock,
            "--data-root", str(case.root)]


def complete_roundtrip(tmp_path, set_attr, *, background=False, entry=main):
    case = scope(tmp_path)
    expected, trace = install_decoder(set_attr, case, mode="background" if background else "normal")
    args = extraction_args(case)
    original = case.original.read_bytes()
    result = run("produce-local-488-plane", args, "--out", case.bundle, entry=entry)
    assert result.exit_code == 0, result.output or result.exception
    assert result.output.strip() == "NATIVE_488_EXTRACTED"
    assert trace == ["header", "lazy"]
    assert {p.name for p in case.bundle.iterdir()} == {
        "extraction.json", "request.json", "producer.json", "plane.npy",
    }
    plane = np.load(case.bundle / "plane.npy", allow_pickle=False)
    np.testing.assert_array_equal(expected, plane)
    request = json.loads((case.bundle / "request.json").read_bytes())
    assert request["original"]["selector"] == "series=NA;scene=NA;position=1;t=0;z=2;c=1"
    assert request["original"]["frame_id"] == "invented-native-frame"
    assert request["plane"]["array_sha256"] == segmentation_array_sha256(expected)
    assert request["calibration"] == {"status": "not_applied", "receipt_sha256": None}
    receipt = json.loads((case.bundle / "extraction.json").read_bytes())
    assert receipt["detector_voxel_xy_um"] == [0.2, 0.3] and not receipt["registration_applied"]
    assert not receipt["independent_extraction_verified"] and not receipt["authority_authenticated_by_software"]
    before = {path.name: path.read_bytes() for path in case.bundle.iterdir()}
    result = run("verify-local-488-plane", args, "--bundle", case.bundle, entry=entry)
    assert result.exit_code == 0 and result.output.strip() == "NATIVE_488_REPLAY_MATCH"
    assert trace == ["header", "lazy", "header", "lazy"]
    assert before == {path.name: path.read_bytes() for path in case.bundle.iterdir()}
    assert case.original.read_bytes() == original
    analyzed = case.base / "nuclear-roster"
    switches = roster_args(case)
    invalid = switches.copy()
    invalid[5], invalid[7] = args[3], args[5]
    result = run("export-local-roster", invalid, "--out", analyzed, entry=entry)
    assert result.exit_code == 1 and not analyzed.exists()
    result = run("export-local-roster", switches, "--out", analyzed, entry=entry)
    assert result.exit_code == 0, result.output or result.exception
    manifest = json.loads((analyzed / "nuclear_roster.json").read_bytes())
    assert manifest["population_status"] == ("OBSERVED_EMPTY" if background else "OBSERVED")
    assert len(manifest["detections"]) == (0 if background else 2)
    assert manifest["segmentation"]["labels_file_sha256"] == roster._sha(
        (analyzed / "labels.npy").read_bytes()
    )
    assert not manifest["local_ingress"]["independent_extraction_verified"]
    return case, args, trace


@pytest.mark.parametrize("background", [False, True])
def test_nd2_to_independently_cleared_roster(tmp_path, monkeypatch, background):
    complete_roundtrip(tmp_path, monkeypatch.setattr, background=background)


def test_dense_native_488_roster_has_no_48_detection_truncation(tmp_path, monkeypatch):
    case = scope(tmp_path)
    case.selection["header"]["sizes"].update(Y=86, X=86)
    expected, trace = install_decoder(monkeypatch.setattr, case, mode="dense")
    args = extraction_args(case)
    produced = run("produce-local-488-plane", args, "--out", case.bundle)
    assert produced.exit_code == 0, produced.output or produced.exception
    np.testing.assert_array_equal(np.load(case.bundle / "plane.npy", allow_pickle=False), expected)
    replayed = run("verify-local-488-plane", args, "--bundle", case.bundle)
    assert replayed.exit_code == 0, replayed.output or replayed.exception
    assert trace == ["header", "lazy", "header", "lazy"]

    roster_options = roster_args(case)
    exported = []
    for name in ("dense-roster", "dense-replay-roster"):
        target = case.base / name
        result = run("export-local-roster", roster_options, "--out", target)
        assert result.exit_code == 0, result.output or result.exception
        exported.append(tuple((target / f).read_bytes() for f in ("nuclear_roster.json", "labels.npy")))
    assert exported[0] == exported[1]

    manifest = json.loads(exported[0][0])
    detections = manifest["detections"]
    assert manifest["population_status"] == "OBSERVED"
    assert manifest["segmentation"]["retained_count"] == len(detections) == 64
    assert len({row["detection_uid"] for row in detections}) == 64
    assert {row["area_px"] for row in detections} == {16}
    assert manifest["segmentation"]["labels_file_sha256"] == roster._sha(exported[0][1])


def test_absent_axes_have_explicit_zero_and_na_in_selector(tmp_path, monkeypatch):
    case = scope(tmp_path)
    case.selection["indices"] = {"position": 0, "time": 0, "z": 0}
    header = case.selection["header"]
    header["axis_order"] = list("CYX")
    header["sizes"] = {axis: header["sizes"][axis] for axis in "CYX"}
    expected, _ = install_decoder(monkeypatch.setattr, case)
    assert run("produce-local-488-plane", extraction_args(case), "--out", case.bundle).exit_code == 0
    request = json.loads((case.bundle / "request.json").read_bytes())
    assert request["original"]["selector"] == "series=NA;scene=NA;position=NA;t=NA;z=NA;c=1"
    np.testing.assert_array_equal(expected, np.load(case.bundle / "plane.npy", allow_pickle=False))


@pytest.mark.parametrize("defect", [
    "lock", "denied", "wrong-purpose", "edited-day", "edited-site", "edited-channel", "edited-position",
    "index", "coordinate-cap", "digest", "stale-size", "output-exists", "original-branch",
    "checkout", "blank-root", "original-link", "unsupported-axis",
])
def test_rejects_invalid_scope_before_decoder(tmp_path, monkeypatch, defect):
    case = scope(tmp_path)
    output = case.bundle
    overrides = {}
    if defect == "denied":
        overrides["decision"] = "DENIED"
    elif defect == "wrong-purpose":
        overrides["purpose"] = local_roster.PURPOSE
    elif defect == "index":
        case.selection["indices"]["z"] = 3
    elif defect == "coordinate-cap":
        case.selection["header"]["sizes"]["T"] = 100_001
    elif defect == "digest":
        case.selection["original"]["sha256"] = "0" * 64
    elif defect == "stale-size":
        case.original.write_bytes(case.original.read_bytes() + b"changed")
    elif defect == "output-exists":
        case.bundle.mkdir()
        (case.bundle / "sentinel").write_bytes(b"untouched")
    elif defect == "original-branch":
        output = case.original.parent / "out"
    elif defect == "checkout":
        (case.bundle.parent / ".git").touch()
    elif defect == "original-link":
        moved = case.base / "invented-other.nd2"
        case.original.rename(moved)
        case.original.symlink_to(moved)
    elif defect == "unsupported-axis":
        case.selection["header"]["axis_order"].append("S")
        case.selection["header"]["sizes"]["S"] = 1
    args = extraction_args(case, **overrides)
    if defect == "lock":
        args[5] = "0" * 64
    elif defect == "blank-root":
        args[-1] = " "
    elif defect == "edited-day":
        case.selection["day"] = 16  # Valid schedule, not the authorized bytes.
        dump(Path(args[1]), case.selection)
    elif defect == "edited-site":
        case.selection["site_or_scope"] = "other-invented-field"
        dump(Path(args[1]), case.selection)
    elif defect == "edited-channel":
        case.selection["channel_map"]["561"], case.selection["channel_map"]["488"] = "green", "red"
        dump(Path(args[1]), case.selection)
    elif defect == "edited-position":
        case.selection["indices"]["position"] = 0
        dump(Path(args[1]), case.selection)

    def forbidden():
        pytest.fail("opened decoder after invalid preflight")

    monkeypatch.setattr(nd2_tools, "_require_nd2", forbidden)
    result = run("produce-local-488-plane", args, "--out", output)
    assert result.exit_code == 1 and "Error:" in result.output, result.exception
    assert str(tmp_path) not in result.output
    if defect == "output-exists":
        assert (case.bundle / "sentinel").read_bytes() == b"untouched"
    else:
        assert not output.exists()


@pytest.mark.parametrize("mode,expected_trace", [
    ("header-drift", ["header"]), ("all-zero", ["header", "lazy"]),
    ("modify-original", ["header", "lazy"]),
])
def test_rejects_decode_mismatch_without_output(tmp_path, monkeypatch, mode, expected_trace):
    case = scope(tmp_path)
    _, trace = install_decoder(monkeypatch.setattr, case, mode=mode)
    result = run("produce-local-488-plane", extraction_args(case), "--out", case.bundle)
    assert result.exit_code == 1 and "Error:" in result.output
    assert trace == expected_trace and not case.bundle.exists()


@pytest.mark.parametrize("mode", [
    "collapsed-loops", "unsupported-loop", "wrong-loop-count", "wrong-loop-order", "wrong-sequence-count",
])
def test_summary_axes_do_not_hide_ambiguous_native_loops(tmp_path, monkeypatch, mode):
    case = scope(tmp_path)
    _, trace = install_decoder(monkeypatch.setattr, case, mode=mode)
    result = run("produce-local-488-plane", extraction_args(case), "--out", case.bundle)
    assert result.exit_code == 1 and "Error:" in result.output
    assert trace == ["header"] and not case.bundle.exists()


@pytest.mark.parametrize("defect", ["shifted-rehashed", "wrong-frame", "wrong-day", "wrong-z", "unfinished"])
def test_readonly_replay_rejects_changed_bundle(tmp_path, monkeypatch, defect):
    case, args, trace = complete_roundtrip(tmp_path, monkeypatch.setattr)
    paths = {name: case.bundle / (name + ".json") for name in ("request", "producer", "extraction")}
    manifests = {name: json.loads(path.read_bytes()) for name, path in paths.items()}
    if defect == "unfinished":
        paths["extraction"].unlink()
    elif defect == "shifted-rehashed":
        payload = case.bundle / "plane.npy"
        shifted = np.roll(np.load(payload, allow_pickle=False), 1, axis=0)
        np.save(payload, shifted, allow_pickle=False)
        manifests["request"]["plane"] = {
            "file_sha256": roster._sha(payload.read_bytes()),
            "array_sha256": segmentation_array_sha256(shifted),
        }
        manifests["extraction"]["plane"] = manifests["request"]["plane"]
    elif defect == "wrong-frame":
        manifests["request"]["original"]["frame_id"] = "invented-different-native-frame"
    elif defect == "wrong-day":
        manifests["request"]["day"] = 16
    elif defect == "wrong-z":
        manifests["request"]["original"]["selector"] = "series=NA;scene=NA;position=1;t=0;z=0;c=1"
    if defect != "unfinished":
        def write_canonical(role):
            data = roster._encoded(manifests[role]) + b"\n"
            paths[role].write_bytes(data)
            return roster._sha(data)

        request_sha = write_canonical("request")
        manifests["producer"]["request_sha256"] = request_sha
        manifests["extraction"]["request_sha256"] = request_sha
        manifests["extraction"]["producer_receipt_sha256"] = write_canonical("producer")
        write_canonical("extraction")
    before = {path.name: path.read_bytes() for path in case.bundle.iterdir()}
    result = run("verify-local-488-plane", args, "--bundle", case.bundle)
    assert result.exit_code == 1 and "Error:" in result.output
    assert trace.count("lazy") == (2 if defect == "unfinished" else 3)
    assert before == {path.name: path.read_bytes() for path in case.bundle.iterdir()}


def test_interrupted_bundle_has_no_success_marker_and_is_not_overwritten(tmp_path, monkeypatch):
    case = scope(tmp_path)
    _, trace = install_decoder(monkeypatch.setattr, case)
    args = extraction_args(case)
    write = local_roster._write

    def interrupted(directory, name, data):
        if name == ".extraction.tmp":
            raise OSError("invented interrupted receipt write")
        write(directory, name, data)

    monkeypatch.setattr(local_roster, "_write", interrupted)
    result = run("produce-local-488-plane", args, "--out", case.bundle)
    assert result.exit_code == 1 and not (case.bundle / "extraction.json").exists()
    remaining = {path.name: path.read_bytes() for path in case.bundle.iterdir()}
    assert remaining.keys() == {"request.json", "producer.json", "plane.npy"}
    assert run("verify-local-488-plane", args, "--bundle", case.bundle).exit_code == 1
    assert run("produce-local-488-plane", args, "--out", case.bundle).exit_code == 1
    assert trace == ["header", "lazy"]
    assert remaining == {path.name: path.read_bytes() for path in case.bundle.iterdir()}
