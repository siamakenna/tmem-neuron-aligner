"""Authorized native ND2-to-roster inputs and exact, read-only selection replay."""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from .. import nd2_tools
from ..audit_v1 import sparse_tracking_benchmark as sparse
from ..audit_v1.full_plate import plain
from . import local_roster as local
from . import roster
from .segmentation import segmentation_array_sha256

SELECTION_SCHEMA = "tmem.local_488_nd2_selection.v1"
CLEARANCE_SCHEMA = "tmem.local_488_nd2_extraction_clearance.v1"
EXTRACTION_SCHEMA = "tmem.local_488_nd2_extraction.v1"
PURPOSE = "LOCAL_ND2_488_EXTRACTION_AND_REPLAY_ONLY"
SUPPORT = "ORIGINAL_PHYSICAL_FIELD"
ROLES = {"405", "561", "488"}
INDEX_AXES = {"position": "P", "time": "T", "z": "Z"}
NATIVE_LOOPS = {"XYPosLoop": "P", "TimeLoop": "T", "NETimeLoop": "T", "ZStackLoop": "Z"}
MAX_INDEXED_FRAMES = 100_000  # Bound the decoder's lazy coordinate chunk grid.
_need = roster._need


@contextmanager
def _regular(directory, name, cap, role):
    """Open one bounded regular file within an already guarded directory."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        before = os.fstat(fd)
        _need(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= cap,
              f"Require a bounded regular file for {role}.")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream, before
        after = os.stat(name, dir_fd=directory, follow_symlinks=False)
        _need(local._state(before) == local._state(os.fstat(fd)) == local._state(after),
              f"The {role} changed during verification.")
    finally:
        os.close(fd)


def _plain_path(value):
    _need(bool(os.fspath(value).strip()), "Provide a nonblank, explicit local path.")
    return plain(Path(value))


def _read_small(directory, name, cap, role):
    with _regular(directory, name, cap, role) as (stream, info):
        payload = stream.read(info.st_size + 1)
        _need(len(payload) == info.st_size, f"The {role} changed during verification.")
    return payload


def _metadata(path, role, expected):
    try:
        path = _plain_path(path)
        _need(path.suffix == ".json", "Explicit JSON metadata is required.")
        with local._absolute_directory(path.parent) as directory:
            payload = _read_small(directory, path.name, local.METADATA_CAP, role)
        _need(roster._sha(payload) == expected, "Metadata digest mismatch.")

        def finite(value):
            number = float(value)
            _need(math.isfinite(number), "Nonfinite metadata number.")
            return number

        return path, json.loads(
            payload.decode("utf-8-sig"), object_pairs_hook=sparse._unique_object,
            parse_constant=sparse._invalid_constant, parse_float=finite,
        )
    except (OSError, ValueError, TypeError, RecursionError):
        raise roster.RosterError(f"Check the {role} path, JSON and exact SHA-256.") from None


def _header_contract(header):
    roster._fields(header, {"axis_order", "sizes", "dtype", "channel_names", "is_rgb"},
                   "reviewed ND2 header")
    axes, sizes, names = (header[key] for key in ("axis_order", "sizes", "channel_names"))
    _need(
        isinstance(axes, list) and all(isinstance(axis, str) and axis in "PTZCYX"
                                       and len(axis) == 1 for axis in axes)
        and len(set(axes)) == len(axes) and isinstance(sizes, dict) and set(axes) == set(sizes)
        and all(type(size) is int and size > 0 for size in sizes.values())
        and [axis for axis in axes if axis in "YX"] == ["Y", "X"]
        and sizes.get("C") == 3 and header["is_rgb"] is False,
        "Require exact non-RGB native axes with three independent channels and residual YX order.",
    )
    _need(math.prod(sizes.get(axis, 1) for axis in "PTZ") <= MAX_INDEXED_FRAMES,
          "The native P/T/Z grid exceeds the bounded ND2 selection scope.")
    _need(
        isinstance(names, list) and len(names) == 3
        and all(isinstance(name, str) and name.strip() and "\0" not in name for name in names)
        and len(set(names)) == 3, "Require three distinct, explicit native channel labels.",
    )
    _need(isinstance(header["dtype"], str), "Require an explicit numeric native dtype.")
    try:
        dtype = np.dtype(header["dtype"])
    except (TypeError, ValueError):
        raise roster.RosterError("Require an explicit numeric native dtype.") from None
    shape = [sizes["Y"], sizes["X"]]
    _need(dtype.kind in "iuf" and 0 < dtype.itemsize <= 8
          and roster._shape(shape) and math.prod(shape) * sizes["C"] * dtype.itemsize
          <= 3 * roster.MAX_BYTES, "Native frame dtype or size is outside the roster scope.")
    return shape, dtype


def _selection(value):
    roster._fields(value, {
        "schema_version", "well", "site_or_scope", "day", "site_evidence_ref",
        "channel_mapping_evidence_ref", "producer_ref", "support", "original",
        "indices", "header", "channel_map", "segmentation",
    }, "local ND2 extraction selection")
    _need(value["schema_version"] == SELECTION_SCHEMA and value["support"] == SUPPORT
          and all(local._ref(value[key]) for key in (
              "site_evidence_ref", "channel_mapping_evidence_ref", "producer_ref",
          )), "Require reviewed physical-field and channel mapping evidence references.")
    original = value["original"]
    roster._fields(original, {"path", "size_bytes", "sha256", "id", "frame_id", "acquisition_id"},
                   "original ND2 source")
    parts, size = local._file_spec({key: original[key] for key in ("path", "size_bytes")},
                                  "original")
    _need(len(parts) > 1 and parts[-1].lower().endswith(".nd2"),
          "The original must be ND2 in its own branch under the approved data root.")
    shape, dtype = _header_contract(value["header"])
    sizes, names = value["header"]["sizes"], value["header"]["channel_names"]
    roster._fields(value["channel_map"], ROLES, "reviewed channel mapping")
    labels = tuple(value["channel_map"].values())
    _need(all(isinstance(label, str) for label in labels) and set(labels) == set(names),
          "The reviewed channel mapping must match all native labels exactly once.")
    channel = names.index(value["channel_map"]["488"])
    selected = {"C": channel}
    roster._fields(value["indices"], set(INDEX_AXES), "native P/T/Z indices")
    for key, axis in INDEX_AXES.items():
        index = value["indices"][key]
        _need(type(index) is int and 0 <= index < sizes.get(axis, 1),
              "The declared P/T/Z index is outside the reviewed native header.")
        if axis in sizes:
            selected[axis] = index
    p, t, z = (selected.get(axis, "NA") for axis in "PTZ")
    request = {
        "schema_version": roster.REQUEST_SCHEMA,
        "evidence_type": roster.SOURCE_BOUND,
        "fixture": None,
        "well": value["well"], "site_or_scope": value["site_or_scope"], "day": value["day"],
        "status": "observed", "identity_channel": "488", "coordinate_space": "native",
        "original": {
            **{key: original[key] for key in ("id", "frame_id", "acquisition_id", "sha256")},
            "shape_yx": shape, "selector": f"series=NA;scene=NA;position={p};t={t};z={z};c={channel}",
        },
        "registered": None, "transform": None, "registration_qc": "missing",
        "calibration": {"status": "not_applied", "receipt_sha256": None},
        "plane": None, "segmentation": value["segmentation"],
    }
    roster._validate_request_metadata(request)
    local._retained_references(request)
    local._baseline_metadata(value["segmentation"])
    return request, parts, size, selected, dtype


def _voxel_xy(image):
    try:
        voxel = image.voxel_size()
        xy = [float(voxel.x), float(voxel.y)]
    except (AttributeError, TypeError, ValueError, OverflowError, RuntimeError, OSError):
        return None
    return xy if all(math.isfinite(x) and x > 0 for x in xy) else None


def _check_native_loops(image, sizes):
    """Reject flattened axes that cannot represent the original native index."""
    indexed = {}
    for loop in image.experiment:
        axis = NATIVE_LOOPS.get(loop.type)
        _need(axis is not None and axis not in indexed and type(loop.count) is int
              and 0 < loop.count <= MAX_INDEXED_FRAMES,
              "Repeated or unsupported native ND2 loop; the selection is ambiguous.")
        indexed[axis] = loop.count
    sequence_count = image.attributes.sequenceCount
    reported = [(axis, count) for axis, count in sizes.items() if axis in "PTZ" and count != 1]
    native = [(axis, count) for axis, count in indexed.items() if count != 1]
    _need(reported == native and type(sequence_count) is int
          and sequence_count == math.prod(indexed.values()) <= MAX_INDEXED_FRAMES,
          "Native ND2 loops, sequence count and reviewed axes do not agree.")


def _decode(stream, header, selected, shape, dtype):
    """Verify the header before computing a plane while the unnamed fd stays live."""
    try:
        nd2 = nd2_tools._require_nd2()
    except ImportError:
        raise roster.RosterError("Install the toolkit's ND2 extra to decode this selection.") from None
    try:
        # The decoder owns a duplicate, not the descriptor used for hash and state checks.
        stream.seek(0)
        with (
            os.fdopen(os.dup(stream.fileno()), "rb") as decoder_stream,
            nd2.ND2File(decoder_stream) as image,
        ):
            sizes = dict(image.sizes)
            names = [getattr(getattr(channel, "channel", channel), "name", None)
                     for channel in image.metadata.channels]
            _need(
                list(sizes) == header["axis_order"] and sizes == header["sizes"]
                and all(type(size) is int for size in sizes.values())
                and names == header["channel_names"] and np.dtype(image.dtype) == dtype
                and image.is_rgb is False,
                "The decoded ND2 header does not match the reviewed axes, dtype, or labels.",
            )
            _check_native_loops(image, sizes)
            pixels, axes = nd2_tools._select_nd2_array(
                image, selected, roster.MAX_BYTES, synchronous=True,
            )
            _need(axes == ["Y", "X"] and pixels.shape == tuple(shape)
                  and pixels.dtype == dtype and np.isfinite(pixels).all(),
                  "The decoded ND2 selection is not the exact finite native YX plane.")
            # A decoder may return zeros without indicating that the packed frame is missing.
            _need(np.any(pixels),
                  "An all-zero 488 plane is ambiguous with a missing ND2 frame; no observation exported.")
            return np.array(pixels, order="C", copy=True), _voxel_xy(image)
    except roster.RosterError:
        raise
    except Exception:  # noqa: BLE001 - Vendor exceptions may expose unpublished metadata.
        raise roster.RosterError("The decoder could not read the bound native ND2 header or plane.") from None


def _open_original(root_fd, parts, size, expected, header, selected, shape, dtype):
    try:
        with local._directory(parts[:-1], lambda: os.dup(root_fd)) as source:
            with _regular(source, parts[-1], local.SOURCE_CAP, "original ND2") as (stream, info):
                _need(info.st_size == size, "The original ND2 size does not match the reviewed selection.")
                digest = hashlib.sha256()
                remaining = size
                while remaining:
                    block = stream.read(min(local.CHUNK, remaining))
                    _need(bool(block), "The original ND2 ended during hashing.")
                    digest.update(block)
                    remaining -= len(block)
                _need(not stream.read(1) and local._state(info) == local._state(os.fstat(stream.fileno()))
                      and digest.hexdigest() == expected, "The original ND2 SHA-256 or file state does not match.")
                pixels, voxel = _decode(stream, header, selected, shape, dtype)
            with local._directory(parts[:-1], lambda: os.dup(root_fd)) as present:
                current = os.stat(parts[-1], dir_fd=present, follow_symlinks=False)
                _need(local._state(info) == local._state(current), "The original ND2 locator changed during extraction.")
            return pixels, voxel
    except OSError:
        raise roster.RosterError("Cannot safely read the reviewed original ND2.") from None


def _materialize(request, value, output_rel, selected, pixels, voxel, selection_sha, clearance_sha):
    plane = roster._npy(pixels)
    request["plane"] = {"file_sha256": roster._sha(plane),
                        "array_sha256": segmentation_array_sha256(pixels)}
    request_payload = roster._encoded(request) + b"\n"
    producer = {
        "schema_version": local.PRODUCER_SCHEMA,
        "producer_ref": value["producer_ref"],
        "request_sha256": roster._sha(request_payload),
        "original_488_index": selected["C"],
        "files": {
            "original": {key: value["original"][key] for key in ("path", "size_bytes")},
            "registered": None, "calibration_receipt": None,
            "plane": {"path": (output_rel / "plane.npy").as_posix(), "size_bytes": len(plane)},
        },
    }
    local._producer(producer, producer["request_sha256"], request, True)
    producer_payload = roster._encoded(producer) + b"\n"
    receipt = {
        "schema_version": EXTRACTION_SCHEMA, "status": "NATIVE_488_EXTRACTED",
        "selection_sha256": selection_sha, "extraction_clearance_sha256": clearance_sha,
        "original_sha256": request["original"]["sha256"],
        "request_sha256": producer["request_sha256"],
        "producer_receipt_sha256": roster._sha(producer_payload),
        "plane": request["plane"], "shape_yx": list(pixels.shape), "dtype": pixels.dtype.str,
        "coordinate_space": "native", "detector_voxel_xy_um": voxel,
        "calibration": request["calibration"], "registration_applied": False,
        "authority_authenticated_by_software": False, "independent_extraction_verified": False,
        "scientific_accuracy_evaluated": False,
    }
    return {
        "extraction.json": roster._encoded(receipt) + b"\n",
        "request.json": request_payload,
        "producer.json": producer_payload,
        "plane.npy": plane,
    }


def _location(root_path, location, original_parts, selection_path, clearance_path, *, verify):
    try:
        root = _plain_path(root_path)
        path = _plain_path(location)
        relative = path.relative_to(root)
        _need(root != root.parent and root.is_dir() and relative.parts
              and relative.parts[0] != original_parts[0], "Destination overlaps the original branch.")
        local._file_spec({"path": (relative / "plane.npy").as_posix(), "size_bytes": 1}, "plane")
        if not verify:
            from ..researcher import _check_output

            _check_output(path, (selection_path, clearance_path, root.joinpath(*original_parts[:-1])))
        return root, relative
    except (OSError, ValueError, TypeError):
        raise roster.RosterError(
            "Choose a safe bundle in a separate branch under the explicit private data root, outside Git."
        ) from None


def _write_bundle(parent, name, payloads):
    os.mkdir(name, mode=0o700, dir_fd=parent)
    with local._directory((name,), lambda: os.dup(parent)) as directory:
        for filename in ("plane.npy", "request.json", "producer.json"):
            local._write(directory, filename, payloads[filename])
        local._write(directory, ".extraction.tmp", payloads["extraction.json"])
        os.rename(".extraction.tmp", "extraction.json", src_dir_fd=directory, dst_dir_fd=directory)


def run_selection(selection, extraction_clearance, expected_extraction_clearance_sha256,
                  data_root, location, *, verify=False):
    """Produce a native bundle or compare one against a read-only fresh decode."""
    local._require_protected_io()
    lock = expected_extraction_clearance_sha256
    _need(sparse._digest(lock), "Supply the independently communicated extraction clearance SHA-256.")
    clearance_path, clearance = _metadata(extraction_clearance, "extraction clearance", lock)
    roster._fields(clearance, {"schema_version", "purpose", "decision", "authority_ref", "selection_sha256"},
                   "extraction clearance")
    _need(clearance["schema_version"] == CLEARANCE_SCHEMA and clearance["purpose"] == PURPOSE
          and clearance["decision"] == "APPROVED" and local._ref(clearance["authority_ref"])
          and sparse._digest(clearance["selection_sha256"]),
          "Require approved clearance for local native 488 extraction and replay.")
    selection_sha = clearance["selection_sha256"]
    selection_path, value = _metadata(selection, "reviewed selection", selection_sha)
    request, parts, size, selected, dtype = _selection(value)
    root, rel = _location(data_root, location, parts, selection_path, clearance_path, verify=verify)
    try:
        with local._absolute_directory(root) as root_fd:
            # Compare actual filesystem identities as well as lexical branch names.
            original_branch = os.stat(parts[0], dir_fd=root_fd, follow_symlinks=False)
            _need(stat.S_ISDIR(original_branch.st_mode), "The original ND2 branch is not a safe directory.")
            if verify or len(rel.parts) > 1:
                output_branch = os.stat(rel.parts[0], dir_fd=root_fd, follow_symlinks=False)
                _need(stat.S_ISDIR(output_branch.st_mode)
                      and not os.path.samestat(original_branch, output_branch),
                      "The destination overlaps the original ND2 branch.")
            parent_parts = rel.parts if verify else rel.parts[:-1]
            with local._directory(parent_parts, lambda: os.dup(root_fd)) as directory:
                saved = None
                if verify:
                    saved = {
                        name: _read_small(directory, name, roster.MAX_BYTES if name == "plane.npy"
                                          else local.METADATA_CAP, "bundle " + name)
                        for name in ("extraction.json", "request.json", "producer.json", "plane.npy")
                    }
                pixels, voxel = _open_original(
                    root_fd, parts, size, request["original"]["sha256"], value["header"],
                    selected, request["original"]["shape_yx"], dtype,
                )
                payloads = _materialize(request, value, rel, selected, pixels, voxel, selection_sha, lock)
                if verify:
                    _need(saved == payloads,
                          "The bundle does not match exact native 488 replay; no correspondence verified.")
                else:
                    _write_bundle(directory, rel.name, payloads)
    except OSError:
        raise roster.RosterError(
            "Cannot safely open or finish the private extraction bundle; verify its paths and completeness."
        ) from None
    return "NATIVE_488_REPLAY_MATCH" if verify else "NATIVE_488_EXTRACTED"
