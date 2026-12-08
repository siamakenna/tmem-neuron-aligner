"""Run the reviewed original-ND2 well workflow from installed package code."""

from __future__ import annotations

import csv
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

from ..audit_v1.full_plate import private_output
from ..audit_v1.well_checkpoints import atomic as write_json, read_json, writer_lock
from ..delivery import file_record
from ..well_intake import CHANNELS, digest, validate_manifest, validate_nd2_metadata


STATUS = "RUN_STATUS.json"
DECLARATION = "input_and_code_provenance.json"
FINALIZED = "checkpoint_complete.json"
EXCLUDED = {STATUS, FINALIZED, "writer.lock"}
SCHEMA = "tmem.installed_original_nd2_well.v1"


def _stage_process(name, module, arguments, out):
    log = out / (name + ".log")
    with log.open("x", encoding="utf-8") as stream:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-m", f"tmem_align.well_workflows.{module}", *arguments],
            cwd=out, env={**os.environ, "MPLBACKEND": "Agg"}, stdout=stream,
            stderr=subprocess.STDOUT, check=False,
        )
    if result.returncode:
        raise RuntimeError(f"{name} failed; inspect {log}")


def _check_headers(plan):
    from ..nd2_tools import inspect_nd2

    headers = {}
    for visit in plan["visits"]:
        offsets = set()
        for item in visit["files"]:
            report = inspect_nd2(item["path"])
            try:
                validate_nd2_metadata(item, report, plan["geometry"])
                retained = [axis for axis in report["sizes"] if axis in "CYX"]
                if retained != list("CYX"):
                    raise ValueError("Selected ND2 planes must retain CYX in that order")
                for tile in item["tiles"]:
                    offset = (tile["y_px"], tile["x_px"])
                    if offset in offsets:
                        raise ValueError("Duplicate reviewed tile placement")
                    offsets.add(offset)
            except ValueError as exc:
                raise ValueError(f"Day {visit['day']} {item['path']}: {exc}") from exc
            headers[(visit["day"], item["path"])] = report
    return headers


def _make_binding(manifest, mode):
    original = file_record(manifest)
    plan = validate_manifest(read_json(manifest), manifest.parent)
    if file_record(manifest) != original:
        raise ValueError("Manifest changed during validation")
    return plan, _binding(manifest, original, plan, mode)


def _binding(manifest, original, plan, mode):
    package = Path(__file__).resolve().parents[1]
    dependencies = {}
    for name in ("tmem-neuron-aligner", "numpy", "scipy", "scikit-image", "nd2",
                 "pandas", "tifffile", "pillow", "dask"):
        try:
            dependencies[name] = version(name)
        except PackageNotFoundError:
            dependencies[name] = None
    return {"schema": SCHEMA, "mode": mode, "manifest": str(manifest),
            "manifest_size_sha256": original, "inputs": plan["input_sha256"],
            "code_sha256": {p.relative_to(package).as_posix(): file_record(p)["sha256"]
                            for p in sorted(package.rglob("*.py"))},
            "runtime": {"python": platform.python_version(), "platform": platform.platform(),
                        "packages": dependencies}}


def _artifacts(out):
    records = {}
    for path in sorted(out.rglob("*")):
        relative = path.relative_to(out).as_posix()
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError(f"Linked or special checkpoint path: {relative}")
        if path.is_file() and relative not in EXCLUDED:
            records[relative] = file_record(path)
    return records


def trace_original_nd2_well(manifest, out, *, validate_only=False, check_headers=False, resume=False):
    """Run the historical whole-well contract with an exact reuse-only resume.

    A partial or failed directory is retained. Use a new directory for any
    separately authorized rerun. Header checks parse metadata and never call
    the pixel extraction path.
    """
    if check_headers and not validate_only:
        raise ValueError("--check-headers is only needed with --validate-only")
    mode = ("header_only" if check_headers else "contract_only") if validate_only else "execute"
    manifest = Path(manifest).expanduser().absolute()
    if manifest.is_symlink():
        raise ValueError("Use a regular manifest file, not a symlink")
    manifest = manifest.resolve()
    out = Path(out).expanduser().absolute()
    if out.is_symlink():
        raise ValueError("Use a regular output directory, not a symlink")
    out = out.resolve()
    if resume:
        if not all((out / name).is_file() and not (out / name).is_symlink()
                   for name in (STATUS, DECLARATION, FINALIZED, "writer.lock")):
            raise ValueError("No finalized checkpoint to reuse. Partial output is preserved.")
        with writer_lock(out):
            seal = read_json(out / FINALIZED)
            if seal != {"schema": SCHEMA, "status_file": file_record(out / STATUS)}:
                raise ValueError("Incompatible resume: finalized status SHA-256 changed")
            status = read_json(out / STATUS)
            if not status.get("complete") or status.get("schema") != SCHEMA:
                raise ValueError("No finalized checkpoint to reuse. Partial output is preserved.")
            _, binding = _make_binding(manifest, mode)
            if read_json(out / DECLARATION) != binding or status.get("mode") != mode:
                raise ValueError("Incompatible resume: mode, input, installed code or runtime changed")
            if status.get("artifacts") != _artifacts(out):
                raise ValueError("Incompatible resume: output inventory or SHA-256 changed")
            return status

    private_output(out, [manifest])
    status = {"schema": SCHEMA, "mode": mode, "complete": False,
              "header_check_started": False, "pixel_execution_started": False,
              "original_nd2_used": False, "independent_whole_well_validation": False,
              "real_accepted_ids": [], "scientific_inference_ready": False}
    with writer_lock(out):
        try:
            plan, binding = _make_binding(manifest, mode)
            write_json(out / DECLARATION, binding)
            write_json(out / "resolved_manifest.json", plan)
            headers = None
            if mode != "contract_only":
                status["header_check_started"] = True
                headers = _check_headers(plan)
                write_json(out / "header_preflight.json", [
                    {"day": day, "file": path, "metadata": report}
                    for (day, path), report in headers.items()
                ])
            if validate_only:
                status["status"] = ("contract_hashes_and_headers_validated" if headers is not None
                                    else "contract_and_input_hashes_validated")
            else:
                status["pixel_execution_started"] = True
                status.update(execute(plan, out, _stage_process, headers=headers))
            if (status["pixel_execution_started"] or status["header_check_started"]) and (
                plan["input_sha256"] != {path: digest(path) for path in plan["input_sha256"]}
            ):
                raise ValueError("Input changed during execution; outputs require rejection")
            if (file_record(manifest) != binding["manifest_size_sha256"]
                or _binding(manifest, binding["manifest_size_sha256"], plan, mode) != binding):
                raise ValueError("Manifest, code or runtime changed during execution")
            artifacts = _artifacts(out)
        except (Exception, KeyboardInterrupt) as exc:
            status.update(status="interrupted" if isinstance(exc, KeyboardInterrupt) else "blocked_or_failed",
                          error=str(exc) or type(exc).__name__)
            write_json(out / STATUS, status)
            raise
        status.update(complete=True, artifacts=artifacts)
        write_json(out / STATUS, status)
        write_json(out / FINALIZED, {"schema": SCHEMA, "status_file": file_record(out / STATUS)})
        return status


def execute(plan, out, run_stage, *, headers=None):
    import numpy as np
    import tifffile
    from tmem_align.nd2_tools import extract_nd2_selection, inspect_nd2
    from tmem_align.preprocess import preprocess_image
    from tmem_align.audit_v1.stage_trace import StageTrace, verify_trace
    geometry = plan["geometry"]
    write_json(out / "geometry.json", geometry)
    all_tiles, visits = [], []
    metadata_records = []
    for visit in plan["visits"]:
        day = visit["day"]
        folder = out / f"day_{day:02d}"
        folder.mkdir()
        fields = visit["resolved_fields"]
        flat = np.load(fields["flatfield"], allow_pickle=False)
        dark = np.load(fields["darkfield"], allow_pickle=False)
        for item in visit["files"]:
            report = inspect_nd2(item["path"]) if headers is None else headers[(day, item["path"])]
            validate_nd2_metadata(item, report, geometry)
            metadata_records.append({"day": day, "file": item["path"], "metadata": report,
                                     "selection": {k: item[k] for k in ["time_index", "z_index", "max_project_z", "tiles"]}})
            for tile in item["tiles"]:
                tile_root = folder / "tiles" / tile["tile_id"]
                tile_root.mkdir(parents=True)
                raw_path = tile_root / "raw_cyx.ome.tif"
                extract_nd2_selection(item["path"], raw_path, position=tile["position"],
                    time=item["time_index"], z=item["z_index"], max_project_z=item["max_project_z"],
                    max_read_bytes=plan.get("max_selected_read_bytes", 512 * 1024**2))
                with tifffile.TiffFile(raw_path) as image:
                    if image.series[0].axes != "CYX" or image.series[0].shape[0] != 3:
                        raise ValueError("ND2 extraction did not produce exact three-channel CYX")
                    source_raw = image.asarray()
                # Preserve raw_cyx.ome.tif in source order; only the explicitly
                # declared mapping enters the project-order processing path.
                raw = source_raw[item["channel_indices"]]
                trace = StageTrace(tile_root / "preprocessing", metadata={"original_nd2": item["path"],
                    "original_nd2_sha256": item["sha256"], "day": day, "well": plan["well"],
                    "tile": tile, "ic": visit["ic"], "invoked_mode": "nd2-well",
                    "channels": CHANNELS,
                    "source_channel_names": item["source_channel_names"],
                    "channel_indices": item["channel_indices"],
                    "inputs": [{"path": item["path"], "sha256": item["sha256"]}],
                    "scientific_inference_ready": False})
                trace.capture("nd2_read_tile", raw[2], axes="YX", channel="488",
                    why="Preserve the exact selected 488 detector plane read from the original ND2 before correction; all three channels are retained in raw_cyx.ome.tif.",
                    details={"original_nd2_sha256": item["sha256"], "position": tile["position"],
                             "time_index": item["time_index"], "z_index": item["z_index"],
                             "max_project_z": item["max_project_z"], "raw_cyx_path": str(raw_path),
                             "source_channel_indices": item["channel_indices"],
                             "raw_cyx_channel_order": item["source_channel_names"]})
                corrected = preprocess_image(raw, ic_field=flat, darkfield=dark,
                    background_radius=plan.get("background_radius_px"), trace=trace, trace_prefix="detector")
                trace.finish({"status": "executed", "original_nd2_used": True,
                              "ic_field_supplied_not_physically_validated_by_software": True,
                              "real_accepted_ids": [], "scientific_inference_ready": False})
                verify_trace(tile_root / "preprocessing")
                corrected_path = tile_root / "corrected_cyx.ome.tif"
                tifffile.imwrite(corrected_path, corrected, photometric="minisblack", metadata={"axes": "CYX"})
                all_tiles.append(dict(well=plan["well"], day=day, tile_id=tile["tile_id"], path=str(corrected_path),
                    y_px=tile["y_px"], x_px=tile["x_px"], ic_status="applied_with_provenance",
                    ic_provenance=str(tile_root / "preprocessing/provenance.json")))
        tile_manifest = folder / "tiles.csv"
        with tile_manifest.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(all_tiles[-1]))
            writer.writeheader()
            writer.writerows(row for row in all_tiles if row["day"] == day)
        run_stage(f"assemble_day_{day:02d}", "assemble", [
            "--tiles", str(tile_manifest), "--geometry", str(out / "geometry.json"), "--well", plan["well"],
            "--day", str(day), "--out", str(folder / "assembly"),
            "--max-pixels", str(plan.get("max_canvas_pixels", 40_000_000))], out)
        visits.append(dict(well=plan["well"], day=day, assembly_directory=str(folder / "assembly")))
        # This within-attempt progress file can advance until finalization.
        # Each completed snapshot is published atomically for failure inspection.
        metadata_path = out / "nd2_metadata_and_selections.json"
        snapshot = metadata_path.with_suffix(".tmp")
        snapshot.write_text(json.dumps(metadata_records, indent=2, allow_nan=False) + "\n",
                            encoding="utf-8")
        snapshot.replace(metadata_path)
    visits_path = out / "whole_well_visits.csv"
    with visits_path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["well", "day", "assembly_directory"])
        writer.writeheader(); writer.writerows(visits)
    run_stage("whole_well_registration", "registration", [
        "--visits", str(visits_path), "--well", plan["well"], "--out", str(out / "registration"),
        "--max-input-gib", str(plan.get("max_registration_input_gib", 2))], out)
    return dict(status="original_nd2_ic_assembly_registration_executed", original_nd2_used=True,
        original_positions_included="all metadata positions in every declared file",
        independent_whole_well_validation=False,
        placement_model="reviewed integer detector-aligned offsets; no affine/rotation resampling",
        whole_well_visits=9, fresh_tracking_status="pending_new_coordinate_system",
        old_atlas_anchors_reusable=False, scientific_inference_ready=False, real_accepted_ids=[])
