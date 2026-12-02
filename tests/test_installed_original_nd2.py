"""Generated decoder-boundary fixtures for the installed original-well command."""

from __future__ import annotations

import copy
import csv
import json
from pathlib import Path
from types import SimpleNamespace

from click.testing import CliRunner
import dask.array as da
import numpy as np
import pytest
import tifffile

from tmem_align import nd2_tools
from tmem_align.audit_v1.fixtures import neuron_fixture
from tmem_align.cli import main
from tmem_align.delivery import file_record
from tmem_align.well_intake import DAYS


CHANNEL_ORDER = ["405", "561", "488"]
SOURCE_CHANNELS = ["488", "405", "561"]


@pytest.fixture
def well(tmp_path, monkeypatch):
    root = tmp_path / "Generated checkout-independent input"
    root.mkdir()
    manifest = root / "input.json"
    visits = []
    frames = {}
    reference, moving, _ = neuron_fixture()
    for index, day in enumerate(DAYS):
        path = root / f"generated-{day}.nd2"
        path.write_text(f"Generated decoder test token for visit {day}. No microscopy container.\n")
        frame = reference if index == 0 else moving
        original = np.rint(frame[[2, 0, 1]]).astype(np.uint16) + 5
        stack = np.full((2, 2, 2, 3, 96, 64), 3, np.uint16)
        for p, x in enumerate((0, 32)):
            stack[p, 1, 1] = original[:, :, x:x+64]
        frames[path.name] = stack
        visits.append({"day": day, "files": [{
            "path": path.name, "sha256": file_record(path)["sha256"], "time_index": 1,
            "z_index": None if index == 1 else 1, "max_project_z": index == 1,
            "source_channel_names": SOURCE_CHANNELS, "channel_indices": [1, 2, 0],
            "tiles": [{"position": p, "tile_id": f"tile{p}", "y_px": 0, "x_px": x}
                      for p, x in enumerate((0, 32))],
        }]})
    for name, value in [("flatfield", 1), ("darkfield", 5)]:
        np.save(root / f"{name}.npy", np.full((3, 96, 64), value, dtype=np.float32), allow_pickle=False)
    for visit in visits:
        visit["ic"] = {"coordinate_system": "detector", "channel_order": CHANNEL_ORDER,
                       "calibration_id": "generated", "provenance": "generated"}
        for key in ("flatfield", "darkfield"):
            path = root / f"{key}.npy"
            visit["ic"].update({f"{key}_path": path.name, f"{key}_sha256": file_record(path)["sha256"]})
    plan = {"schema_version": "tmem.original_nd2_well.v1", "well": "A01",
            "channel_mapping_evidence": "generated explicit permutation", "visits": visits,
            "geometry": {"well": "A01", "orientation_validated": True, "geometry_id": "generated",
                         "coordinate_evidence": "generated", "coordinate_convention": "YX top-left",
                         "pixel_size_um": 1.0, "channel_order": CHANNEL_ORDER, "canvas_yx": [96, 96],
                         "expected_tile_ids": ["tile0", "tile1"]}}
    manifest.write_text(json.dumps(plan))
    state = {"headers_opened": 0, "pixel_requests": 0, "interrupt_at": None, "bad_axes": False,
             "labels": SOURCE_CHANNELS}

    class GeneratedFile:
        def __init__(self, path):
            self.array = frames[Path(path).name]
            self.shape, self.dtype = self.array.shape, self.array.dtype
            sizes = list(zip("PTZCYX", self.shape))
            if state["bad_axes"]:
                sizes[3], sizes[4] = sizes[4], sizes[3]
            self.sizes = dict(sizes)
            self.is_rgb = False
            self.metadata = SimpleNamespace(channels=[
                SimpleNamespace(channel=SimpleNamespace(name=name)) for name in state["labels"]
            ])

        def __enter__(self):
            state["headers_opened"] += 1
            return self

        def __exit__(self, *args):
            return False

        def voxel_size(self):
            return SimpleNamespace(x=1.0, y=1.0, z=1.0)

        def to_dask(self):
            state["pixel_requests"] += 1
            if state["pixel_requests"] == state["interrupt_at"]:
                raise KeyboardInterrupt()
            return da.from_array(self.array, chunks=(1, 1, 1, 3, 96, 64))

    monkeypatch.setattr(nd2_tools, "_require_nd2", lambda: SimpleNamespace(ND2File=GeneratedFile))
    return root, manifest, plan, frames, state


def invoke(manifest, out, *options):
    return CliRunner().invoke(main, [
        "trace-original-nd2-well", "--manifest", str(manifest), "--out", str(out), *options
    ])


def snapshot(root):
    return {p.relative_to(root).as_posix(): file_record(p) for p in root.rglob("*") if p.is_file()}


def test_contract_and_header_only(well, tmp_path):
    _, manifest, _, _, state = well
    result = invoke(manifest, tmp_path / "contract", "--validate-only")
    assert result.exit_code == 0, result.output
    assert state["headers_opened"] == state["pixel_requests"] == 0
    out = tmp_path / "headers"
    result = invoke(manifest, out, "--validate-only", "--check-headers")
    assert result.exit_code == 0, result.output
    assert state["headers_opened"] == 9 and state["pixel_requests"] == 0
    receipt = json.loads((out / "RUN_STATUS.json").read_text())
    assert receipt["complete"] is True and not receipt["pixel_execution_started"]
    assert "header_preflight.json" in receipt["artifacts"]


@pytest.mark.parametrize("case,message", [
    ("missing_file", "Require original regular .nd2"),
    ("missing_time", "ND2 time index"),
    ("ambiguous_position", "Duplicate ND2 position"),
    ("ambiguous_channels", "source-index permutation"),
    ("unbound_labels", "channel labels differ"),
    ("out_of_range_z", "Z index is outside metadata"),
    ("bad_axis_order", "retain CYX in that order"),
])
def test_refusal_before_pixels(well, tmp_path, case, message):
    root, manifest, plan, _, state = well
    item = plan["visits"][0]["files"][0]
    if case == "missing_file":
        (root / item["path"]).unlink()
    elif case == "missing_time":
        item.pop("time_index")
    elif case == "ambiguous_position":
        item["tiles"][1]["position"] = 0
    elif case == "ambiguous_channels":
        item["channel_indices"] = [1, 1, 0]
    elif case == "unbound_labels":
        state["labels"] = list(reversed(SOURCE_CHANNELS))
    elif case == "out_of_range_z":
        item["z_index"] = 2
    elif case == "bad_axis_order":
        state["bad_axes"] = True
    manifest.write_text(json.dumps(plan))
    out = tmp_path / "refused"
    result = invoke(manifest, out)
    assert result.exit_code != 0 and message in result.output
    receipt = json.loads((out / "RUN_STATUS.json").read_text())
    assert not receipt["complete"] and not receipt["pixel_execution_started"]
    assert state["pixel_requests"] == 0


def test_processing_and_exact_resume(well, tmp_path):
    root, manifest, _, frames, state = well
    before = snapshot(root)
    out = tmp_path / "finished run"
    result = invoke(manifest, out)
    assert result.exit_code == 0, (result.output, result.exception)
    assert state["pixel_requests"] == 18 and state["headers_opened"] == 27
    for day in DAYS:
        for position in range(2):
            tile = out / f"day_{day:02d}" / "tiles" / f"tile{position}"
            raw = tifffile.imread(tile / "raw_cyx.ome.tif")
            expected = frames[f"generated-{day}.nd2"][position, 1, 1]
            np.testing.assert_array_equal(raw, expected)
            corrected = tifffile.imread(tile / "corrected_cyx.ome.tif")
            np.testing.assert_array_equal(corrected, expected[[1, 2, 0]] - 5)
    with (out / "registration/registration_qc.csv").open() as stream:
        qc = list(csv.DictReader(stream))
    assert [(float(row["estimated_y_shift"]), float(row["estimated_x_shift"])) for row in qc] == [
        (0, 0), *[(-4, 6)] * 8
    ]
    assert snapshot(root) == before
    completed = snapshot(out)
    prior_counts = copy.copy(state)
    assert invoke(manifest, out, "--resume").exit_code == 0
    assert snapshot(out) == completed and state == prior_counts
    changed_mode = invoke(manifest, out, "--validate-only", "--resume")
    assert changed_mode.exit_code != 0 and "Incompatible resume" in changed_mode.output
    status_file = out / "RUN_STATUS.json"
    original_status = status_file.read_bytes()
    status_file.write_bytes(original_status.replace(b'"real_accepted_ids": []',
                                                     b'"real_accepted_ids": {}'))
    altered_receipt = invoke(manifest, out, "--resume")
    assert altered_receipt.exit_code != 0 and "finalized status SHA-256 changed" in altered_receipt.output
    status_file.write_bytes(original_status)
    target = out / "registration/registration_qc.csv"
    target.write_bytes(target.read_bytes().replace(b"A01", b"A02", 1))
    edited = snapshot(out)
    refusal = invoke(manifest, out, "--resume")
    assert refusal.exit_code != 0 and "SHA-256 changed" in refusal.output
    assert snapshot(out) == edited and state == prior_counts


def test_interrupted_output_is_preserved(well, tmp_path):
    _, manifest, _, _, state = well
    out = tmp_path / "interrupted run"
    state["interrupt_at"] = 2
    result = invoke(manifest, out)
    assert result.exit_code != 0
    receipt = json.loads((out / "RUN_STATUS.json").read_text())
    assert receipt["status"] == "interrupted" and not receipt["complete"]
    assert (out / "day_08/tiles/tile0/raw_cyx.ome.tif").is_file()
    before = snapshot(out)
    refusal = invoke(manifest, out, "--resume")
    assert refusal.exit_code != 0 and "Partial output is preserved" in refusal.output
    assert snapshot(out) == before and state["pixel_requests"] == 2
