"""The existing original-ND2 input contract, without decoder or checkout dependencies."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re

from .delivery import file_record, write_json


def preflight_well(manifest, out):
    """Check the original-well contract and input hashes without reading pixels."""
    manifest, out = Path(manifest).resolve(), Path(out)
    out.mkdir(exist_ok=False)
    policy = {"pixels_decoded": False, "independent_whole_well_validation": False,
              "scientific_inference_ready": False}
    try:
        pin = file_record(manifest)
        plan = validate_manifest(json.loads(manifest.read_text(encoding="utf-8")), manifest.parent)
        if file_record(manifest) != pin:
            raise ValueError("Well manifest changed during preflight")
        code = file_record(__file__)["sha256"]
        write_json(out / "resolved_manifest.json", plan)
        status = {**policy, "status": "contract_and_input_hashes_validated", "manifest": pin,
                  "well": plan["well"], "input_sha256": plan["input_sha256"],
                  "contract_sha256": code, "visit_count": len(plan["visits"])}
    except (Exception, KeyboardInterrupt) as exc:
        write_json(out / "RUN_STATUS.json", {**policy, "status": "blocked_or_failed",
                                             "error": str(exc)})
        raise
    write_json(out / "RUN_STATUS.json", status)
    return status

DAYS = [8, 12, 16, 20, 25, 29, 32, 36, 39]

CHANNELS = ["405", "561", "488"]

def digest(path):
    path = Path(path)
    before = path.stat()
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(4 * 1024**2), b""):
            value.update(block)
    after = path.stat()
    if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
        raise ValueError("Input changed while hashing: " + str(path))
    return value.hexdigest()

def _integer(value, name, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(name + " must be an explicit integer >= " + str(minimum))

def _text(value, name):
    if not isinstance(value, str) or not value.strip() or "REPLACE" in value.upper():
        raise ValueError("Supply actual " + name)

def _input(base, value, expected, suffix):
    _text(value, "input path")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    if path.suffix.lower() != suffix or path.is_symlink() or not path.is_file():
        raise ValueError(f"Require original regular {suffix} input: {path}")
    if not re.fullmatch(r"[0-9a-f]{64}", str(expected)) or digest(path) != expected:
        raise ValueError("Declared input SHA256 mismatch: " + str(path))
    return path.resolve()

def validate_manifest(value, base):
    """Pure-stdlib contract and source hashes; ND2 decoding is a separate gate."""
    if value.get("schema_version") != "tmem.original_nd2_well.v1":
        raise ValueError("Unsupported original-ND2 manifest schema")
    well = value.get("well")
    if not re.fullmatch(r"[A-P](?:0[1-9]|1[0-9]|2[0-4])", str(well)):
        raise ValueError("Supply a valid well identifier")
    geometry = value.get("geometry", {})
    if geometry.get("well") != well or geometry.get("orientation_validated") is not True:
        raise ValueError("Require reviewed orientation/complete-well geometry for this well")
    for field in ["geometry_id", "coordinate_evidence", "coordinate_convention"]:
        _text(geometry.get(field), field)
    if geometry.get("channel_order") != CHANNELS:
        raise ValueError("Require explicit 405/561/488 channel order")
    _text(value.get("channel_mapping_evidence"), "channel-mapping evidence")
    pixel = geometry.get("pixel_size_um")
    if isinstance(pixel, bool) or not isinstance(pixel, (int, float)) or not math.isfinite(pixel) or pixel <= 0:
        raise ValueError("Require finite positive detector pixel size")
    canvas = geometry.get("canvas_yx")
    if not isinstance(canvas, list) or len(canvas) != 2:
        raise ValueError("Require explicit shared canvas_yx")
    for number in canvas:
        _integer(number, "canvas dimension", 1)
    expected = geometry.get("expected_tile_ids")
    if (not isinstance(expected, list) or not expected or len(set(expected)) != len(expected)
            or any(not isinstance(t, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", t) for t in expected)):
        raise ValueError("Require complete unique filename-safe expected tile IDs")
    visits = value.get("visits", [])
    if [visit.get("day") for visit in visits] != DAYS:
        raise ValueError("Require exactly all nine chronological visits")
    radius = value.get("background_radius_px")
    if radius is not None:
        _integer(radius, "background radius", 1)
    max_pixels = value.get("max_canvas_pixels", 40_000_000)
    _integer(max_pixels, "max_canvas_pixels", 1)
    _integer(value.get("max_selected_read_bytes", 512 * 1024**2), "max_selected_read_bytes", 1)
    registration_gib = value.get("max_registration_input_gib", 2)
    if isinstance(registration_gib, bool) or not isinstance(registration_gib, (int, float)) or not math.isfinite(registration_gib) or registration_gib <= 0:
        raise ValueError("Require finite positive max_registration_input_gib")
    if canvas[0] * canvas[1] > max_pixels:
        raise ValueError("Shared canvas exceeds declared memory guard")
    inputs, resolved, used_observations = {}, [], set()
    for visit in visits:
        day = visit["day"]
        ic = visit.get("ic", {})
        if ic.get("coordinate_system") != "detector":
            raise ValueError("IC fields must be in detector coordinates, before any stitching")
        if ic.get("channel_order") != CHANNELS:
            raise ValueError("Declare IC channel_order as 405/561/488 after the source-index mapping")
        for name in ["calibration_id", "provenance"]:
            _text(ic.get(name), "IC " + name)
        fields = {}
        for name in ["flatfield", "darkfield"]:
            path = _input(base, ic.get(name + "_path"), ic.get(name + "_sha256"), ".npy")
            fields[name] = str(path)
            inputs[str(path)] = ic[name + "_sha256"]
        files = visit.get("files", [])
        if not files:
            raise ValueError(f"Day{day}: no original ND2 files declared")
        seen_tiles, seen_paths, prepared = [], set(), []
        for item in files:
            path = _input(base, item.get("path"), item.get("sha256"), ".nd2")
            if str(path) in seen_paths:
                raise ValueError("Declare each ND2 file once per visit, with its full position roster")
            seen_paths.add(str(path))
            _integer(item.get("time_index"), "ND2 time index")
            if type(item.get("max_project_z")) is not bool:
                raise ValueError("Declare max_project_z true or false explicitly")
            if item["max_project_z"]:
                if item.get("z_index") is not None:
                    raise ValueError("Max-Z projection requires z_index=null")
            else:
                _integer(item.get("z_index"), "ND2 Z index")
            names = item.get("source_channel_names")
            if not isinstance(names, list) or len(names) != 3:
                raise ValueError("Declare the exact three ordered source channel names")
            for name in names:
                _text(name, "source channel name")
            indices = item.get("channel_indices")
            if (not isinstance(indices, list) or len(indices) != 3
                    or any(type(index) is not int for index in indices)
                    or sorted(indices) != [0, 1, 2]):
                raise ValueError("Declare channel_indices as the source-index permutation for 405/561/488")
            tiles = item.get("tiles", [])
            if not tiles:
                raise ValueError("Every ND2 needs an explicit complete position roster")
            positions = set()
            for tile in tiles:
                _integer(tile.get("position"), "ND2 position")
                if tile["position"] in positions:
                    raise ValueError("Duplicate ND2 position")
                positions.add(tile["position"])
                observation = (str(path), item["time_index"], item.get("z_index"),
                               item["max_project_z"], tile["position"])
                if observation in used_observations:
                    raise ValueError("The same ND2 observation cannot represent multiple visits")
                used_observations.add(observation)
                seen_tiles.append(tile.get("tile_id"))
                _integer(tile.get("y_px"), "tile y offset")
                _integer(tile.get("x_px"), "tile x offset")
            inputs[str(path)] = item["sha256"]
            prepared.append({**item, "path": str(path)})
        if sorted(seen_tiles) != sorted(expected):
            raise ValueError(f"Day{day}: missing/duplicate/unexpected tile; cannot claim complete well")
        resolved.append({**visit, "files": prepared, "resolved_fields": fields})
    return {**value, "visits": resolved, "input_sha256": inputs}

def validate_nd2_metadata(item, report, geometry):
    sizes = report["sizes"]
    if any(type(size) is not int or size < 1 for size in sizes.values()):
        raise ValueError("ND2 axis sizes must be positive integers")
    if report.get("is_rgb") or set(sizes) - set("PTCZYX") or sizes.get("C") != 3 or not {"Y", "X"}.issubset(sizes):
        raise ValueError("Require explicit non-RGB ND2 axes P/T/C/Z/Y/X and three independent channels")
    if report.get("channel_names") != item["source_channel_names"]:
        raise ValueError("ND2 source channel labels differ from the reviewed mapping")
    positions = sorted(tile["position"] for tile in item["tiles"])
    if positions != list(range(sizes.get("P", 1))):
        raise ValueError("Every acquired ND2 position must be included exactly once; no implicit P=0")
    if item["time_index"] >= sizes.get("T", 1):
        raise ValueError("Requested ND2 time index is outside metadata")
    if item["max_project_z"] and "Z" not in sizes:
        raise ValueError("Max-Z requested but ND2 has no Z axis")
    if not item["max_project_z"] and item["z_index"] >= sizes.get("Z", 1):
        raise ValueError("Requested ND2 Z index is outside metadata")
    voxel = report.get("voxel_size") or {}
    if any(not isinstance(voxel.get(k), (int, float)) or not math.isclose(voxel[k], geometry["pixel_size_um"], rel_tol=1e-4, abs_tol=1e-9)
           for k in ["x_um", "y_um"]):
        raise ValueError("ND2 detector pixel calibration differs from declared reviewed geometry")
    for tile in item["tiles"]:
        if tile["y_px"] + sizes["Y"] > geometry["canvas_yx"][0] or tile["x_px"] + sizes["X"] > geometry["canvas_yx"][1]:
            raise ValueError("An acquired tile extends outside the reviewed shared canvas")
