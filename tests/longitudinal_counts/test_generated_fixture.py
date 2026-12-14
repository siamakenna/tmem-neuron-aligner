"""GENERATED software fixture: no NIH/cohort images, ND2 reader, model or weights.

Exercises the imported production measurement, archive and reporting functions.
A deterministic test-only mask provider represents an existing segmentation;
this test does not validate or run Cellpose segmentation.
"""

import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from tmem_align.analysis.array_archive import save_array_archive
from tmem_align.analysis.longitudinal_counts import (
    add_baseline_changes,
    prepare_channels,
    quantify_frame,
    segment_nuclei,
)
from tmem_align.analysis.nuclear_signal import quantify_nuclear_mng
from tmem_align.analysis.spatial_comparisons import spatial_tiles

TOOLS = Path(__file__).resolve().parents[2] / "tools/longitudinal_counts"


class GeneratedMaskProvider:
    """Test fixture only; never used by a processing entrypoint."""

    def __init__(self, labels):
        self.labels = labels

    def eval(self, image, **parameters):
        image[:] = 0.5  # Deliberately reproduce an in-place model normalization.
        return self.labels, None, None


def test_generated_array_to_verified_report_without_cellpose(tmp_path):
    out = tmp_path / "GENERATED_not_biological_data"
    for name in ("frames", "preprocessed", "qc"):
        (out / name).mkdir(parents=True)
    rows = []
    for day in (101, 102):
        # This synthetic schedule differs from the historical fork profile on purpose.
        raw = np.empty((2, 12, 12), dtype=np.uint16)
        raw[0] = 120 + day
        raw[1] = 100 if day == 101 else 200
        raw[:, :2] = 0
        original = raw.copy()
        green, red, valid = prepare_channels(raw, scale=2)
        labels = np.zeros(green.shape, dtype=np.uint32)
        labels[1:3, 1:3] = 7
        if day == 101:
            labels[4, 4] = 2
        masks = segment_nuclei(GeneratedMaskProvider(labels), green, {})
        np.testing.assert_array_equal(raw, original)
        assert np.all(green[valid] == 120 + day)
        metric, cells = quantify_frame(red, masks, valid, pixel_um=0.5, scale=2, background=10)
        nuclear = quantify_nuclear_mng(green, masks, valid, scale=2)
        tiles = spatial_tiles(green, red, valid, masks, pd.DataFrame(cells), 0.5, 2)
        assert tiles.nuclei_count.sum() == metric["nuclei_count"] == nuclear["mng_nuclei_count_check"]
        assert tiles.valid_area_mm2.sum() == pytest.approx(metric["area_mm2"])
        assert metric["mcherry_integrated_raw"] == raw[1, 2:].sum()
        metric.update(
            well="Z99", day=day, green_mean_raw=float(green[valid].mean()),
            mcherry_saturated_fraction=0,
        )
        rows.append(metric)
        key = f"Z99_d{day}"
        save_array_archive(out / "preprocessed" / f"{key}.npz", green=green, red=red, valid=valid)
        save_array_archive(out / "frames" / f"{key}_labels.npz", labels=masks)
        pd.DataFrame(cells).to_csv(out / "frames" / f"{key}_nuclei.csv", index=False)
    frame = add_baseline_changes(pd.DataFrame(rows), baseline_day=101)
    assert frame.iloc[1].nuclei_count_fold_baseline == 0.5
    assert frame.iloc[1].mcherry_mean_raw_fold_baseline == 2
    frame.to_csv(out / "well_day_metrics.csv", index=False)
    pd.DataFrame({
        "well": ["Z99", "Z99"], "day": [101, 102],
        "exposure_488_ms": [100, 100], "exposure_561_ms": [100, 100],
    }).to_csv(out / "image_inventory.csv", index=False)
    (out / "config.json").write_text(json.dumps({
        "wells": ["Z99"], "days": [101, 102], "scale": 2,
        "fixture": "GENERATED: existing masks; no model, ND2 or biological validation",
        "versions": {"cellpose": "NOT_RUN_GENERATED_FIXTURE"},
    }))
    command = [sys.executable, str(TOOLS / "report_longitudinal_counts.py"), "--output", str(out)]
    result = subprocess.run(command, text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    completion = json.loads((out / "completion.json").read_text())
    assert completion == {"complete": True, "completed": 2, "expected": 2, "missing": []}
    verification = pd.read_csv(out / "artifact_verification.csv")
    assert (verification.green_mean_recalculation == "pass").all()
    assert (verification.red_arithmetic == "pass").all()
    endpoint = pd.read_csv(out / "endpoint_summary.csv").iloc[0]
    assert endpoint["Nuclei change (%)"] == -50
    assert endpoint["Raw mCherry mean change (%)"] == 100
    assert "NOT_RUN_GENERATED_FIXTURE" in (out / "report.html").read_text()
    # A changed saved camera-unit array must fail report verification.
    path = out / "preprocessed/Z99_d101.npz"
    with np.load(path, allow_pickle=False) as stored:
        altered = {name: stored[name] for name in stored.files}
    altered["green"] += 1
    save_array_archive(path, **altered)
    rejected = subprocess.run(command, text=True, capture_output=True)
    assert rejected.returncode != 0
    assert "saved green mean changed" in rejected.stderr
    assert json.loads((out / "completion.json").read_text())["complete"] is False


def test_checkpoint_config_is_explicit_hashed_and_relative_to_config(tmp_path):
    runtime = runpy.run_path(str(TOOLS / "runtime_config.py"))
    # Generated sentinel bytes exercise only hash validation, never a model loader.
    checkpoint = tmp_path / "GENERATED_NON_MODEL.bin"
    checkpoint.write_bytes(b"GENERATED sentinel; this is not Cellpose weights")
    config = tmp_path / "runtime.json"
    config.write_text(json.dumps({
        "weights_path": checkpoint.name,
        "weights_sha256": hashlib.sha256(checkpoint.read_bytes()).hexdigest(),
    }))
    _, found = runtime["read_model_config"](config)
    assert found == checkpoint.resolve()
    checkpoint.write_bytes(b"modified sentinel")
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        runtime["read_model_config"](config)


def test_plate_refuses_implicit_historical_profile():
    command = [sys.executable, str(TOOLS / "run_plate_counts.py")]
    result = subprocess.run(command, text=True, capture_output=True)
    assert result.returncode != 0
    assert "--profile" in result.stderr and "--input-manifest" in result.stderr


def test_per_well_cli_requires_explicit_scientific_settings():
    result = subprocess.run(
        [sys.executable, str(TOOLS / "run_longitudinal_counts.py")],
        text=True, capture_output=True,
    )
    assert result.returncode != 0
    for field in ("--wells", "--days", "--scale", "--baseline-day", "--model-config"):
        assert field in result.stderr
