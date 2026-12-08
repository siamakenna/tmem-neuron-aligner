"""Contracts for the installed entry points and their new delivery boundaries."""

import csv
import json
from pathlib import Path

from click.testing import CliRunner
import numpy as np
import pytest
import tifffile

from tmem_align.audit_v1.fixtures import neuron_fixture
from tmem_align.catalog import KEY, RETURN_SCHEMA, catalog_rosters
from tmem_align.cli import main
from tmem_align.delivery import ENTRYPOINT, MANIFEST, PLAN_SCHEMA, file_record, package_evidence
from tmem_align.delivery import verify_evidence, write_json
from tmem_align.demo import run_demo
from tmem_align.native.measurements import measure_regions
from tmem_align.well_intake import preflight_well


def evidence_plan(tmp_path):
    src = tmp_path / "staged source.html"
    src.write_text("example")
    plan = tmp_path / "plan.json"
    write_json(plan, {"schema": PLAN_SCHEMA, "entrypoint": ENTRYPOINT,
                      "files": [{"path": ENTRYPOINT, "source": str(src),
                                 "source_id": "generated fixture", **file_record(src)}]})
    return plan, src


def test_package_resume_and_same_size_substitution(tmp_path):
    plan, src = evidence_plan(tmp_path)
    out = tmp_path / "result with spaces"
    result = package_evidence(plan, out)
    initial = file_record(out / MANIFEST)
    assert package_evidence(plan, out, resume=True) == result
    assert file_record(out / MANIFEST) == initial
    assert "source" not in result["files"][0]
    (out / ENTRYPOINT).write_text("ExAMPle")
    with pytest.raises(ValueError, match="SHA-256 differs"):
        verify_evidence(out)
    (out / ENTRYPOINT).unlink()
    with pytest.raises(ValueError, match="Missing"):
        verify_evidence(out)
    src.write_text("stale")
    with pytest.raises(ValueError, match="Plan source"):
        package_evidence(plan, tmp_path / "another")


def test_refuse_escape_and_interruption(tmp_path, monkeypatch):
    plan, _ = evidence_plan(tmp_path)
    raw = json.loads(plan.read_text())
    raw["files"][0]["path"] = "../outside"
    other = tmp_path / "bad-plan.json"
    write_json(other, raw)
    with pytest.raises(ValueError, match="Noncanonical"):
        package_evidence(other, tmp_path / "no-output")
    assert not (tmp_path / "no-output").exists()

    def interrupted(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr("tmem_align.delivery.shutil.copyfileobj", interrupted)
    output = tmp_path / "interrupted"
    with pytest.raises(KeyboardInterrupt):
        package_evidence(plan, output)
    assert json.loads((output / "FAILED.json").read_text())["complete"] is False
    assert not (output / MANIFEST).exists()
    with pytest.raises(ValueError, match="incomplete"):
        package_evidence(plan, output, resume=True)


def test_catalog_retains_duplicate_counts_and_refuses_stale_returns(tmp_path):
    key = dict(zip(KEY, ["G", "scope", "A01", "T0", "tile", "source"]))
    row = {**key, "source_sha256": "a" * 64, "source_frame_uid": "frame-1",
           "source_selector": '{"T":0}', "well_eligibility": "BLOCKED"}
    roster = tmp_path / "records.csv"
    dup = {**row, "visit": "T1"}
    with roster.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=row)
        writer.writeheader()
        writer.writerows([row, dup, dup])
    example = {**row, "retention": "assembled_only", "footprint": "unknown",
               "custodian": "generated", "version": "v1", "returned_at": "2026-12-02",
               "authority_record": "generated fixture"}
    path = tmp_path / "returns.json"
    write_json(path, {"schema": RETURN_SCHEMA, "records": [example, {**example, "visit": "T1"},
                                                            {**example, "visit": "T999"}]})
    before = file_record(roster)
    report = catalog_rosters([roster], tmp_path / "catalog", returns=path)
    assert report["record_count"] == 3
    assert report["summary"]["well_eligibility"]["BLOCKED"] == 3
    assert report["records"][1]["audit_flags"] == ["DUPLICATE_SOURCE_KEY"]
    assert report["affected_returns"][0]["acceptance"].startswith("BOUND_AFFECTED_ROW")
    assert [r["acceptance"] for r in report["affected_returns"][1:]] == ["REFUSED", "REFUSED"]
    assert file_record(roster) == before


def test_declared_geometry_blocks_before_read(tmp_path):
    source = tmp_path / "manifest.json"
    write_json(source, {"schema_version": "tmem.original_nd2_well.v1", "well": "E05",
                        "geometry": {"well": "E05", "orientation_validated": False}})
    out = tmp_path / "preflight"
    with pytest.raises(ValueError, match="reviewed orientation"):
        preflight_well(source, out)
    receipt = json.loads((out / "RUN_STATUS.json").read_text())
    assert receipt["pixels_decoded"] is False
    assert receipt["status"] == "blocked_or_failed"


def test_region_support_observer_cannot_mutate_inputs():
    labels = np.zeros((24, 24), dtype=np.uint8)
    labels[5:9, 5:9] = 1
    image = np.full(labels.shape, 10, dtype=np.uint16)
    expected = measure_regions(image, labels, {})
    seen = []

    def observer(**support):
        seen.append(support["background_sample_mask"].sum())
        for array in support.values():
            array[...] = 0

    observed = measure_regions(image, labels, {}, record_support=observer)
    assert observed == expected
    assert seen[0] > 0 and labels.sum() == 16 and np.all(image == 10)


def test_demo_two_paths_and_exact_resume(tmp_path):
    a, b = tmp_path / "one fixture", tmp_path / "another fixture"
    first = run_demo(a)
    assert first["observed_shift_yx_px"] == [-4, 6]
    assert first["known_truth"]["nuclear_signed_sums"] == [500, -50]
    assert run_demo(b) == first
    assert file_record(a / MANIFEST) == file_record(b / MANIFEST)
    assert run_demo(a, resume=True) == first


def test_original_stitch_and_register_installed_commands(tmp_path):
    ref, moving, _ = neuron_fixture()
    geometry = tmp_path / "geometry.json"
    write_json(geometry, {"well": "A01", "orientation_validated": True,
                          "geometry_id": "generated-known-placement",
                          "coordinate_evidence": "generated-known-placement",
                          "canvas_yx": [96, 96], "pixel_size_um": 1.0,
                          "channel_order": ["405", "561", "488"], "expected_tile_ids": ["0", "1"]})
    rows, tile_csv = [], tmp_path / "tiles.csv"
    for day, arr in [(8, ref), (12, moving)]:
        for i, x in enumerate([0, 32]):
            tile = tmp_path / f"tile_{day}_{i}.ome.tif"
            tifffile.imwrite(tile, arr[:, :, x:x+64], metadata={"axes": "CYX"},
                             photometric="minisblack")
            rows.append({"well": "A01", "day": day, "tile_id": str(i), "y_px": 0,
                         "x_px": x, "path": tile.name, "ic_status": "not_applied"})
    with tile_csv.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    runner = CliRunner()
    visit_list = tmp_path / "visits.csv"
    with visit_list.open("w") as stream:
        stream.write("well,day,assembly_directory\n")
        for day in [8, 12]:
            out = tmp_path / f"day{day}"
            response = runner.invoke(main, ["assemble-well", "--tiles", str(tile_csv),
                                            "--geometry", str(geometry), "--well", "A01",
                                            "--day", str(day), "--out", str(out)])
            assert response.exit_code == 0, response.output
            stream.write(f"A01,{day},{out.name}\n")
    out = tmp_path / "register"
    result = runner.invoke(main, ["register-assembled", "--visits", str(visit_list),
                    "--day", "8", "--day", "12", "--well", "A01", "--out", str(out)])
    assert result.exit_code == 0, result.output
    with (out / "registration_qc.csv").open() as stream:
        r = list(csv.DictReader(stream))[-1]
    assert (float(r["estimated_y_shift"]), float(r["estimated_x_shift"])) == (-4, 6)
