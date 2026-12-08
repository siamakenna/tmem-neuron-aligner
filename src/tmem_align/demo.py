"""A bounded, generated example using the installed processing functions."""

from __future__ import annotations

import csv
from html import escape
from importlib.metadata import version
from importlib.resources import files
import json
from pathlib import Path
import platform
from string import Template

import numpy as np
from PIL import Image

from . import __version__
from .audit_v1.contracts import strict_overlap
from .audit_v1.display import LUT, make_overlay
from .audit_v1.fixtures import illumination_fixture, neuron_fixture
from .audit_v1.stage_trace import StageTrace, array_sha256, verify_trace
from .audit_v1.stitching import Tile, assemble_well, stage_to_pixel
from .audit_v1.visualization import propose_lut_bbox, render_preview
from .delivery import file_record, seal_generated, verify_evidence, write_json
from .native.measurements import measure_regions
from .native.segmentation import segment_nuclei
from .preprocess import preprocess_image
from .register import register_translation


SOURCE_ID = "generated:tmem-demo-v1"
BASE_COMMIT = "36cc9830a7f662efcd3b35995c47e2bb4aba8e24"


def _refusal(function, required_message):
    try:
        function()
    except ValueError as exc:
        if required_message.lower() not in str(exc).lower():
            raise
        return str(exc)
    raise AssertionError(f"Expected refusal for {required_message}")


def _stitch(trace):
    reference, moving, _ = neuron_fixture()
    tile_offsets = [(0, 0), (0, 32), (32, 0), (32, 32)]
    mosaics, audits = [], []
    for visit, frame in enumerate((reference, moving)):
        prefix = f"visit{visit}"
        tiles = [Tile(f"tile{n}", frame[:, y:y + 64, x:x + 64], y, x)
                 for n, (y, x) in enumerate(tile_offsets)]
        for tile in tiles:
            trace.capture(f"{prefix}_{tile.tile_id}", tile.image, axes="CYX",
                          why="A generated constituent supports one part of this visit.",
                          parameters={"top_left_yx_px": [tile.y, tile.x],
                                      "coordinate_frame": "synthetic common canvas"})
        mosaic, coverage, seams = assemble_well(tiles, (96, 96))
        np.testing.assert_array_equal(mosaic, frame)
        coverage_values, counts = np.unique(coverage, return_counts=True)
        np.testing.assert_array_equal(coverage_values, [1, 2, 4])
        np.testing.assert_array_equal(counts, [4096, 4096, 1024])
        assert all(all(value == 0 for value in s["mean_abs_difference_by_channel"]) for s in seams)
        trace.capture(f"{prefix}_mosaic", mosaic, axes="CYX",
                      parents=tuple(f"{prefix}_{t.tile_id}" for t in tiles),
                      why="Assemble one visit using explicit YX placement and mean overlap blending.",
                      details={"seams": seams, "unit": "generated stored intensity"})
        trace.capture(f"{prefix}_support", coverage, parents=(f"{prefix}_mosaic",),
                      why="Count the tiles supporting each mosaic pixel.",
                      details={"array_role": "support_count", "display_range": [0, 4]})
        mosaics.append(mosaic)
        audits.append({"visit_id": f"GENERATED_{visit}", "seams": seams,
                       "coverage_counts": dict(zip(map(str, coverage_values), map(int, counts)))})
    gap, gap_coverage, _ = assemble_well(tiles[:-1], (96, 96))
    assert np.count_nonzero(gap_coverage == 0) == 1024
    assert np.isnan(gap[:, gap_coverage == 0]).all()
    blend, _, _ = assemble_well([
        Tile("a", np.full((3, 2, 2), 10), 0, 0),
        Tile("b", np.full((3, 2, 2), 14), 0, 1),
    ], (2, 3))
    np.testing.assert_array_equal(blend[2], [[10, 12, 14], [10, 12, 14]])
    controls = {
        "missing_tile_uncovered_pixels": int(np.count_nonzero(gap_coverage == 0)),
        "missing_tile_alignment_refusal": _refusal(
            lambda: register_translation(reference, gap, channel_index=2), "finite real pixels"),
        "duplicate_tile_refusal": _refusal(lambda: assemble_well(tiles + [tiles[0]], (96, 96)),
                                           "duplicate tile"),
        "off_axis_refusal": _refusal(lambda: stage_to_pixel(
            (1, 2), (0, 0), 1, [[1, 0.1], [0, 1]]), "signed permutation"),
        "empty_common_support_refusal": _refusal(
            lambda: strict_overlap((96, 96), [(0, 0), (96, 0)]), "bounds"),
        "overlap_10_and_14": float(blend[2, 0, 1]),
    }
    aligned, shift, _ = register_translation(
        *mosaics, max_shift_pixels=12, robust_preprocess=False, mask_percentile=20,
        channel_index=2, trace=trace, trace_prefix="align")
    np.testing.assert_array_equal(shift, (-4, 6))
    bounds = strict_overlap((96, 96), [(0, 0), shift])
    return mosaics, aligned, shift, vars(bounds), audits, controls


def _native(trace, out):
    raw488 = np.full((48, 48), 10, dtype=np.uint16)
    raw488[18:23, 14:19] = 100
    raw488[18:23, 22:27] = 120
    raw561 = np.full_like(raw488, 10)
    raw561[18:23, 14:19] = 30
    raw561[18:23, 22:27] = 8
    settings = {"threshold_method": "absolute", "threshold": 50,
                "gaussian_sigma_px": 0.0, "min_area_px": 1, "deblend": False}
    labels, diagnostics = segment_nuclei(raw488, settings)
    truth = np.zeros(raw488.shape, dtype=np.uint32)
    truth[18:23, 14:19], truth[18:23, 22:27] = 1, 2
    np.testing.assert_array_equal(labels, truth)
    trace.capture("native_488_input", raw488, why="Use the generated identity channel only.")
    trace.capture("native_488_threshold", raw488 > 50, parents=("native_488_input",),
                  why="Absolute 488 threshold before component labeling.", parameters=settings)
    trace.capture("native_labels", labels, parents=("native_488_threshold",),
                  why="Two candidate masks are compared exactly against their known pixel labels.",
                  parameters=settings, details={"array_role": "labels"})
    trace.capture("native_561_input", raw561, channel="561",
                  why="Retain red values in the original generated detector units.")
    measurement = {"background_method": "constant", "background_value": 10,
                   "perinuclear_inner_radius_px": 0, "perinuclear_outer_radius_px": 3,
                   "puncta_method": "none"}
    def record_support(*, nuclear_labels, retained_ring_labels, multiply_claimed, background_sample_mask):
        assert array_sha256(nuclear_labels) == array_sha256(labels)
        trace.capture("retained_ring_labels", retained_ring_labels, channel="561",
                      parents=("native_labels", "native_561_input"), parameters=measurement,
                      why="Save retained perinuclear measurement support after excluding all shared claims.",
                      details={"array_role": "labels", "units": "label ID, native fixture YX"})
        trace.capture("shared_ring_excluded", multiply_claimed, channel="561",
                      parents=("retained_ring_labels",), why="Exclude pixels claimed by both candidate rings.")
        if background_sample_mask is not None:
            raise AssertionError("The constant background fixture must not claim a sampled support")
        trace.capture("red_background_sampling", channel="561", status="skipped",
                      parents=("native_561_input",), parameters=measurement,
                      why="Use the known generated background of 10 with no sampling or estimation.")

    rows = measure_regions(raw561, labels, measurement, record_support=record_support)
    assert [r["nuclear_area_px"] for r in rows] == [25, 25]
    assert [r["nuclear_corrected_sum"] for r in rows] == [500, -50]
    assert all(r["perinuclear_ownership_uncertain"] for r in rows)
    assert all(r["perinuclear_candidate_area_px"] == r["perinuclear_area_px"] +
               r["perinuclear_ambiguous_pixels"] for r in rows)
    assert all(r["nuclear_puncta_count"] is None for r in rows)
    header = ["source_id", "detection_label", "nuclear_area_px", "nuclear_raw_sum",
              "nuclear_corrected_sum", "background", "perinuclear_area_px",
              "perinuclear_candidate_area_px", "perinuclear_ambiguous_pixels",
              "perinuclear_ownership_uncertain", "puncta_detection_status", "nuclear_puncta_count"]
    with (out / "MEASUREMENTS.csv").open("x", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=header, extrasaction="ignore")
        writer.writeheader()
        writer.writerows({"source_id": SOURCE_ID + ":native-ownership", **r} for r in rows)
    write_json(out / "REGIONAL_MEASUREMENTS.json", {"source_id": SOURCE_ID + ":native-ownership",
               "settings": measurement, "rows": rows, "segmentation_diagnostics": diagnostics})
    trace.capture("temporal_tracking", status="unavailable", parents=("native_labels",),
                  why="The separate native ownership fixture is one frame. It has no temporal links.")
    return {"nuclear_areas_px": [25, 25], "nuclear_signed_sums": [500, -50],
            "shared_ring_pixels_excluded": [r["perinuclear_ambiguous_pixels"] for r in rows]}


def _lut_boxes(out, roi):
    # Three positive levels and a separate bright neighbor expose both policies.
    plane = np.zeros((32, 32), dtype=np.uint16)
    plane[:6, :6] = 30
    plane[3:5, 3:5] = 120
    plane[1, 1], plane[1, 2] = 20, 100
    plane[15:19, 15:19] = 220
    roi = roi.copy()
    qc = {"tracking_adoption": "unchanged", "measurement_status": "unchanged"}
    before = (array_sha256(plane), array_sha256(roi), dict(qc))
    lut = LUT(20, 100, "488", source="fixed generated cutoffs")
    records = {}
    for policy in ("visible", "within_range"):
        record = propose_lut_bbox(plane, lut, anchor_yx=(2, 2), padding=2, range_policy=policy)
        assert record["bounds"]["y0"] == record["bounds"]["x0"] == 0
        assert record["bounds"]["y1"] == record["bounds"]["x1"] == 8
        box = np.zeros(plane.shape, dtype=bool)
        b = record["bounds"]
        box[b["y0"]:b["y1"], b["x0"]:b["x1"]] = True
        overlays = [{"mask": box}]
        if policy == "within_range":
            overlays.append({"mask": box & (plane > lut.high), "color": (255, 70, 30)})
        Image.fromarray(render_preview(plane, lut, overlays=overlays)).save(out / f"{policy}.png")
        records[policy] = record
    assert records["visible"]["mask_count"] == 35 and records["within_range"]["mask_count"] == 31
    cropped_high = propose_lut_bbox(plane, lut, anchor_yx=(3, 3), range_policy="within_range")
    absent = propose_lut_bbox(plane, lut, anchor_yx=(7, 7))
    no_component = propose_lut_bbox(np.zeros_like(plane), lut)
    unanchored = propose_lut_bbox(plane, lut)
    assert cropped_high["status"] == absent["status"] == "anchor_not_in_lut_support"
    assert no_component["status"] == "no_signal" and unanchored["mask_count"] == 35
    assert before == (array_sha256(plane), array_sha256(roi), qc)
    return {**records, "clipped_core_support_lost": 4,
            "low_boundary_excluded": True, "high_boundary_included_within_range": True,
            "bright_neighbor_not_selected": True, "bright_core_anchor_within_range": cropped_high,
            "outside_component_anchor": absent, "no_component": no_component,
            "input_mask_qc_unchanged": True}


def _binding():
    package = Path(__file__).parent
    modules = [*sorted(package.rglob("*.py")),
               package / "resources" / "demo.html", package / "resources" / "viewer.css"]
    return {"source_id": SOURCE_ID, "toolkit_version": __version__, "base_commit": BASE_COMMIT,
            "module_sha256": {p.relative_to(package).as_posix(): file_record(p)["sha256"] for p in modules},
            "dependencies": {name: version(name) for name in
                             ("numpy", "scipy", "scikit-image", "pillow")},
            "python": platform.python_version(), "platform": platform.platform()}


def run_demo(out, *, resume=False):
    """Run or verify the complete immutable generated demo."""
    out = Path(out)
    binding = _binding()
    if resume and out.exists():
        verify_evidence(out)
        verify_trace(out / "trace")
        result = json.loads((out / "DEMO_RESULT.json").read_text(encoding="utf-8"))
        if result.get("binding") != binding:
            raise ValueError("Generated result has a different runtime or code binding")
        return result
    out.mkdir(exist_ok=False)
    try:
        trace = StageTrace(out / "trace", metadata={
            "title": "Generated TMEM106B processing stages", "channels": ["405", "561", "488"],
            "evidence_type": "generated_known_truth", "source_binding": binding,
            "time_basis": "fixture visit index, no acquisition timestamp",
        }, luts={"488": LUT(0, 1600, "488"), "561": LUT(0, 1000, "561")})
        raw, flat, dark = illumination_fixture()
        input_digest = array_sha256(raw)
        corrected = preprocess_image(raw, ic_field=flat, darkfield=dark, trace=trace,
                                     trace_prefix="detector")
        assert corrected.dtype == np.uint16 and int(np.abs(corrected.astype(int) - 1000).max()) <= 1
        assert input_digest == array_sha256(raw)
        mosaics, aligned, shift, bounds, visits, controls = _stitch(trace)
        native = _native(trace, out)
        box_records = _lut_boxes(out, np.ones((32, 32), dtype=bool))
        write_json(out / "LUT_BOXES.json", box_records)
        lut = LUT(0, 1600, "488")
        for name, pixels in [("reference", render_preview(mosaics[0][2], lut)),
                             ("moving", render_preview(mosaics[1][2], lut)),
                             ("overlay", make_overlay(mosaics[0][2], aligned[2], lut))]:
            Image.fromarray(pixels).save(out / f"{name}.png")
        result = {"status": "PASS_GENERATED_ONLY", "binding": binding, "true_shift_yx_px": [-4, 6],
                  "observed_shift_yx_px": list(shift), "phase_error": None, "common_bounds_yx": bounds,
                  "known_truth": {"detector_dtype": str(corrected.dtype),
                                  "detector_range": [int(corrected.min()), int(corrected.max())],
                                  **controls, **native},
                  "visits": visits, "biological_identity": "UNEVALUATED", "fate": "UNCONFIRMED"}
        trace.finish({"shift_yx_px": list(shift), "unit": "generated pixels"})
        write_json(out / "DEMO_RESULT.json", result)
        def figure(path, label):
            return f'<figure><img src="{path}.png" alt="{escape(label)}"><figcaption>{escape(label)}</figcaption></figure>'
        resources = files("tmem_align").joinpath("resources")
        page = Template(resources.joinpath("demo.html").read_text(encoding="utf-8"))
        (out / "START_HERE.html").write_text(page.substitute(
            shift=f"({shift[0]:g}, {shift[1]:g}) pixels, YX",
            views="".join(figure(key, title) for key, title in (
                ("reference", "Reference 488 mosaic"), ("moving", "Moving 488 mosaic"),
                ("overlay", "Reference and registered moving overlay"))),
            boxes="".join(figure(key, key) for key in ("visible", "within_range"))), encoding="utf-8")
        (out / "viewer.css").write_bytes(resources.joinpath("viewer.css").read_bytes())
        verify_trace(out / "trace")
        seal_generated(out, SOURCE_ID, metadata={"kind": "generated_demo", "binding": binding})
        return result
    except (Exception, KeyboardInterrupt) as exc:
        write_json(out / "FAILED.json", {"complete": False, "error": str(exc), "binding": binding})
        raise
