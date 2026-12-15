"""Clearance-bound local ingress for one independently selected 488 plane."""

import hashlib
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path

from ..audit_v1 import registered_admission_export as bridge
from ..audit_v1 import sparse_tracking_benchmark as sparse
from . import roster
from .segmentation import BASELINE_DEFAULTS, _boolean, _number

PRODUCER_SCHEMA = "tmem.local_488_roster_producer.v1"
CLEARANCE_SCHEMA = "tmem.local_488_roster_clearance.v1"
RECEIPT_SCHEMA = "tmem.local_488_roster_ingress.v1"
PURPOSE = "LOCAL_488_NUCLEAR_ROSTER_ONLY"
METADATA_CAP = 64 * 1024
SOURCE_CAP = 8 * 1024**3  # Per original/registered artifact, streamed.
CHUNK = 1024**2
CAPS = {
    "original": (SOURCE_CAP, (".nd2", ".npy")),
    "registered": (SOURCE_CAP, (".npy", ".npy.gz")),
    "calibration_receipt": (METADATA_CAP, (".json",)),
    "plane": (roster.MAX_BYTES, (".npy",)),
}
REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
PART = re.compile(r"[A-Za-z0-9_. -]{1,255}")
_need = roster._need


def _metadata(path, role, lock):
    try:
        known_path, payload, document = bridge._json_bytes(
            path, expected=lock, cap=METADATA_CAP,
        )
    except (OSError, ValueError, TypeError, RecursionError):
        raise roster.RosterError(f"Check the {role} JSON, path and exact SHA-256.") from None
    return known_path, roster._sha(payload), document


def _ref(value):
    return isinstance(value, str) and REFERENCE.fullmatch(value) is not None


def _retained_references(request):
    refs = [request["site_or_scope"]]
    for source in (request["original"], request["registered"]):
        if source is not None:
            refs.extend(source[name] for name in ("id", "frame_id", "acquisition_id") if name in source)
    transform = request["transform"]
    if transform is not None:
        refs.extend((transform["evidence"], transform["assurance"]))
    _need(all(_ref(ref) for ref in refs),
          "Use opaque observation, source and transform references, not locators.")


def _clearance(value):
    roster._fields(value, {
        "schema_version", "purpose", "decision", "authority_ref",
        "request_sha256", "producer_receipt_sha256",
    }, "local roster clearance")
    _need(
        value["schema_version"] == CLEARANCE_SCHEMA and value["purpose"] == PURPOSE
        and value["decision"] == "APPROVED" and _ref(value["authority_ref"])
        and sparse._digest(value["request_sha256"])
        and sparse._digest(value["producer_receipt_sha256"]),
        "Require exact approved clearance for local 488 nuclear roster use.",
    )


def _file_spec(value, role):
    roster._fields(value, {"path", "size_bytes"}, role)
    cap, suffixes = CAPS[role]
    relative, size = value["path"], value["size_bytes"]
    parts = tuple(relative.split("/")) if isinstance(relative, str) and len(relative) <= 1024 else ()
    _need(
        1 <= len(parts) <= 32 and all(
            PART.fullmatch(part) is not None and part == part.strip()
            and part not in (".", "..") for part in parts
        ) and relative.lower().endswith(suffixes),
        f"Require a canonical relative path of the expected type for {role}.",
    )
    _need(type(size) is int and 0 < size <= cap, f"Invalid or over-cap declared size for {role}.")
    return parts, size


def _baseline_metadata(settings):
    """Reject malformed detector values before reading any approved roles."""
    config = BASELINE_DEFAULTS | settings
    try:
        method = config["threshold_method"]
        _need(method in ("otsu", "absolute"), "Invalid baseline threshold method.")
        if method == "absolute" or "threshold" in settings:
            _number(config.get("threshold"), "threshold")
        minimum = _number(config["min_area_px"], "min_area_px", minimum=1, integer=True)
        if config["max_area_px"] is not None:
            _number(config["max_area_px"], "max_area_px", minimum=minimum, integer=True)
        for name in ("deblend", "fill_holes", "exclude_border"):
            _boolean(config[name], name)
        _number(config["closing_radius_px"], "closing_radius_px", minimum=0, integer=True)
        _number(config["peak_min_distance_px"], "peak_min_distance_px",
                minimum=int(config["deblend"]), integer=True)
        _number(config["peak_min_height_px"], "peak_min_height_px", minimum=0)
    except (ValueError, OverflowError):
        raise roster.RosterError("Check the declared baseline segmentation settings.") from None


def _producer(value, sha, request, root):
    roster._fields(value, {
        "schema_version", "producer_ref", "request_sha256", "original_488_index", "files",
    }, "local roster producer receipt")
    _need(
        value["schema_version"] == PRODUCER_SCHEMA and _ref(value["producer_ref"])
        and value["request_sha256"] == sha,
        "Require a producer receipt for the exact observation request.",
    )
    roster._fields(value["files"], set(CAPS), "producer file roles")
    if request["status"] != "observed":
        _need(root is None and value["original_488_index"] is None
              and all(file is None for file in value["files"].values()),
              "Missing or failed observations allow metadata only, without a data root.")
        return {}

    _need(root is not None, "An observed visit requires the approved local data root.")
    selector_index = request["original"]["selector"].rsplit("=", 1)[1]
    index = value["original_488_index"]
    _need(type(index) is int and index >= 0 and str(index) == selector_index,
          "Producer-confirmed 488 index must match the exact original selector.")
    plane = request["plane"]
    roster._fields(plane, {"file_sha256", "array_sha256"}, "selected plane lock")
    _need(all(sparse._digest(digest) for digest in plane.values()),
          "Require exact selected plane file and array SHA-256 locks.")
    locks = {
        "original": request["original"]["sha256"],
        "registered": request["registered"]["sha256"] if request["registered"] else None,
        "calibration_receipt": request["calibration"]["receipt_sha256"],
        "plane": plane["file_sha256"],
    }
    files = {}
    for role, lock in locks.items():
        if lock is not None:
            files[role] = *_file_spec(value["files"][role], role), lock
        else:
            _need(value["files"][role] is None, f"Unexpected file role: {role}.")
    return files


def _require_protected_io():
    _need(
        all(hasattr(os, flag) for flag in ("O_NOFOLLOW", "O_NONBLOCK", "O_DIRECTORY"))
        and {os.open, os.mkdir, os.rename} <= os.supports_dir_fd,
        "This system cannot perform protected local file access.",
    )


@contextmanager
def _directory(components, opener):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = opener()
    try:
        for part in components:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _absolute_directory(path):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    return _directory(path.parts[1:], lambda: os.open(path.anchor, flags))


def _state(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read_role(root_fd, role, parts, size, lock):
    try:
        with _directory(parts[:-1], lambda: os.dup(root_fd)) as directory:
            flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
            with os.fdopen(os.open(parts[-1], flags, dir_fd=directory), "rb") as stream:
                initial = os.fstat(stream.fileno())
                _need(stat.S_ISREG(initial.st_mode) and initial.st_size == size,
                      f"Expected a regular file of the declared size for {role}.")
                digest = hashlib.sha256()
                plane = bytearray() if role == "plane" else None
                remaining = size
                while remaining:
                    block = stream.read(min(CHUNK, remaining))
                    _need(bool(block), f"Incomplete read for {role}.")
                    remaining -= len(block)
                    digest.update(block)
                    if plane is not None:
                        plane.extend(block)
                _need(not stream.read(1) and _state(os.fstat(stream.fileno())) == _state(initial),
                      f"File changed while verifying {role}.")
                _need(digest.hexdigest() == lock, f"SHA-256 mismatch for {role}.")
                return bytes(plane) if plane is not None else None
    except OSError:
        raise roster.RosterError(f"Cannot safely open the declared {role} file.") from None


def _write(directory, name, payload):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=directory), "wb") as stream:
        stream.write(payload)


def _export(output, report, labels):
    # Serialize before creating any output; atomically publish the manifest last.
    manifest = roster._encoded(report) + b"\n"
    mask = None if labels is None else roster._npy(labels)
    with _absolute_directory(output.parent) as parent:
        os.mkdir(output.name, mode=0o700, dir_fd=parent)
        with _directory((output.name,), lambda: os.dup(parent)) as directory:
            if mask is not None:
                _write(directory, "labels.npy", mask)
            _write(directory, ".roster.tmp", manifest)
            os.rename(".roster.tmp", "nuclear_roster.json", src_dir_fd=directory, dst_dir_fd=directory)


def export_local(request_path, producer_path, clearance_path, expected_clearance_sha256, data_root, out):
    """Verify the exact external permission and producer locks before any image read."""
    from ..researcher import _check_output

    _require_protected_io()
    _need(sparse._digest(expected_clearance_sha256),
          "Supply the independently communicated clearance SHA-256.")
    clearance_path, clearance_sha, clearance = _metadata(
        clearance_path, "clearance", expected_clearance_sha256,
    )
    _clearance(clearance)
    request_path, request_sha, request = _metadata(request_path, "request", clearance["request_sha256"])
    producer_path, producer_sha, producer = _metadata(
        producer_path, "producer receipt", clearance["producer_receipt_sha256"],
    )
    _need(isinstance(request, dict) and request.get("evidence_type") == roster.SOURCE_BOUND,
          "The local route accepts only SOURCE_BOUND_488 observations.")
    roster._validate_request_metadata(request)
    _retained_references(request)
    _baseline_metadata(request["segmentation"])
    files = _producer(producer, request_sha, request, data_root)
    inputs = (request_path, producer_path, clearance_path)
    root = None
    if data_root is not None:
        try:
            _need(bool(os.fspath(data_root).strip()), "Require a nonblank explicit root.")
            root = bridge.plain(Path(data_root))
            _need(root != root.parent and root.is_dir(),
                  "Choose an explicit local data directory, not a filesystem root.")
        except (OSError, ValueError):
            raise roster.RosterError("Choose an existing local data directory without symlinks.") from None
        inputs += (root,)
    try:
        output = _check_output(out, inputs)
        with _absolute_directory(output.parent):
            pass
    except (OSError, ValueError):
        raise roster.RosterError("Choose a new private output with an existing safe parent outside Git and the inputs.") from None

    payload, receipts = None, {}
    if root is not None:
        try:
            with _absolute_directory(root) as root_fd:
                for role, (parts, size, lock) in files.items():
                    data = _read_role(root_fd, role, parts, size, lock)
                    receipts[role] = {"sha256": lock, "size_bytes": size}
                    if role == "plane":
                        payload = data
        except OSError:
            raise roster.RosterError("Cannot safely open the approved local data root.") from None
    report, labels = roster.build_observation(request, payload)
    report["request_sha256"] = request_sha
    report["local_ingress"] = {
        "schema_version": RECEIPT_SCHEMA,
        "assurance": "BOUND_LOCAL_BYTES" if files else "METADATA_ONLY_DECLARATION",
        "producer_receipt_sha256": producer_sha,
        "clearance_sha256": clearance_sha,
        "verified_files": receipts,
        "independent_extraction_verified": False,
        "authority_authenticated_by_software": False,
    }
    try:
        _export(output, report, labels)
    except OSError:
        raise roster.RosterError("Could not complete the private output; use a new destination.") from None
    return report
