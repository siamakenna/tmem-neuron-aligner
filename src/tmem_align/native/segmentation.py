"""Experimental full-frame nuclear segmentation using the 488 image only.

No reporter image, condition, fate or future frame enters these functions.
Defaults are an unvalidated baseline, not inherited February soma parameters.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
import os
from dataclasses import asdict
from pathlib import Path
import re
import stat

import numpy as np
from scipy import ndimage as ndi
from skimage.filters import threshold_otsu
from skimage.measure import regionprops
from skimage.segmentation import watershed

from .models import Detection, NuclearMaskBinding

CELLPOSE_VERSION = "4.0.6"
# Process-local only: never reuse a parent process's loaded GPU/model state.
_CELLPOSE_CACHE = {}
_CELLPOSE_CACHE_PID = os.getpid()
BASELINE_DEFAULTS = {
    "backend": "baseline", "threshold_method": "otsu", "gaussian_sigma_px": 1.0,
    "min_area_px": 25, "max_area_px": None, "deblend": True,
    "peak_min_distance_px": 5, "peak_min_height_px": 1.0,
    "closing_radius_px": 0, "fill_holes": True, "exclude_border": False,
}
CELLPOSE_SETTINGS = frozenset({"expected_version", "weights_path", "weights_sha256", "normalize",
    "diameter_px", "flow_threshold", "cellprob_threshold", "model_min_size_px", "model_max_size_fraction",
    "model_bsize", "gpu", "use_bfloat16"})
SEGMENTATION_SETTINGS = frozenset(BASELINE_DEFAULTS) | CELLPOSE_SETTINGS | {"threshold"}


class SegmentationBackendUnavailable(RuntimeError):
    """A configured model cannot run; never substitute another backend silently."""


def segmentation_array_sha256(array):
    """Bind exact dtype/shape/C-order values without normalizing detector data."""
    array = np.asarray(array)
    header = json.dumps({"dtype": array.dtype.str, "shape": list(array.shape)},
                        sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(header)
    digest.update(memoryview(np.ascontiguousarray(array)).cast("B"))
    return digest.hexdigest()


def _settings_contract(settings):
    if not isinstance(settings, dict) or any(not isinstance(key, str) for key in settings):
        raise ValueError("Segmentation settings must be an explicit string-keyed mapping")
    if set(settings) - SEGMENTATION_SETTINGS:
        raise ValueError("Unknown segmentation settings; reporter or future-outcome/condition inputs are not accepted")


def segmentation_backend_status(settings):
    """Artifact preflight only: no model import, construction, download or eval.

    Configured weight verification reads their full contents. Run large-model
    preflight in an allocation; this function is not an inference benchmark.
    """
    _settings_contract(settings)
    backend = settings.get("backend", "baseline")
    common = {"backend": backend, "identity_channel": "488", "input_axes": "YX",
              "coordinate_frame": "raw", "mask_scope": "nuclear_candidates",
              "inference_executed_by_preflight": False, "scientific_accuracy_established": False}
    if backend == "baseline":
        return dict(common, status="AVAILABLE_BASELINE_SOFTWARE_ONLY", model_required=False)
    if backend != "cellpose_sam":
        return dict(common, status="BLOCKED", reason="Unknown backend; no fallback")
    try:
        path, expected, installed = _cellpose_configuration(settings)
        state = _weights_state(path)
        _verify_weights_content(path, expected, state, "Configured weights SHA256 mismatch")
    except SegmentationBackendUnavailable as exc:
        return dict(common, status="BLOCKED", model_required=True, expected_cellpose_version=CELLPOSE_VERSION, reason=str(exc))
    return dict(common, status="ARTIFACT_PRECHECK_PASSED_INFERENCE_NOT_RUN", model_required=True,
                cellpose_version=installed, weights_sha256=expected,
                weights_origin="USER_CONFIGURED_LOCAL_SHA_BOUND; upstream_model_identity_not_certified")


def _number(value, name, *, minimum=None, integer=False):
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.number)):
        raise ValueError(f"{name} must be a finite number")
    if not math.isfinite(float(value)) or (minimum is not None and value < minimum):
        raise ValueError(f"Invalid {name}")
    if integer and int(value) != value:
        raise ValueError(f"{name} must be an integer")
    return int(value) if integer else float(value)


def _boolean(value, name):
    if not isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{name} must be an explicit boolean")
    return bool(value)


def _image(image, *, allow_negative=False):
    array = np.asarray(image)
    if array.ndim != 2 or not all(array.shape) or array.dtype.kind not in "uif":
        raise ValueError("A nonempty two-dimensional real numeric YX image is required")
    if not np.isfinite(array).all():
        raise ValueError("Image contains nonfinite values")
    if not allow_negative and np.any(array < 0):
        raise ValueError("Raw detector intensities must be nonnegative")
    return array


def _validated_labels(labels):
    array = np.asarray(labels)
    if array.ndim != 2 or not all(array.shape) or array.dtype.kind not in "ui":
        raise ValueError("Labels must be a nonempty two-dimensional integer YX array")
    if np.any(array < 0):
        raise ValueError("Label0 is background; negative labels are invalid")
    return array


def _compact(labels):
    """Compact arbitrary integer IDs without allocating an array up to max(ID)."""
    values, inverse = np.unique(labels, return_inverse=True)
    if values[0] == 0:
        compact = inverse.reshape(labels.shape).astype(np.int32)
        ids = values
    else:
        compact = (inverse.reshape(labels.shape) + 1).astype(np.int32)
        ids = np.concatenate([np.zeros(1, dtype=values.dtype), values])
    return compact, ids


def detections_from_labels(labels) -> list[Detection]:
    """Return every nonzero label; row/column centroids and half-open bounds.

    Border and disconnected-label warnings do not remove observations. In
    particular, no red intensity criterion filters this population.
    """
    array = _validated_labels(labels)
    compact, original_ids = _compact(array)
    detections = []
    for region in regionprops(compact):
        y0, x0, y1, x1 = map(int, region.bbox)
        flags = []
        if y0 == 0 or x0 == 0 or y1 == array.shape[0] or x1 == array.shape[1]:
            flags.append("touches_border")
        local = compact[y0:y1, x0:x1] == region.label
        if ndi.label(local)[1] > 1:
            flags.append("disconnected_label")
        detections.append(Detection(label=int(original_ids[region.label]),
            centroid_yx=tuple(float(x) for x in region.centroid), area_px=int(region.area),
            bbox_yxyx=(y0, x0, y1, x1), flags=tuple(flags)))
    return detections


def _disk(radius):
    y, x = np.ogrid[-radius:radius+1, -radius:radius+1]
    return y*y + x*x <= radius*radius


def _markers(mask, minimum_distance, minimum_height):
    distance = ndi.distance_transform_edt(np.pad(mask, 1))[1:-1, 1:-1]
    candidates = mask & (distance >= minimum_height)
    candidates &= distance == ndi.maximum_filter(distance, size=2*minimum_distance+1, mode="constant")
    plateaus, count = ndi.label(candidates)
    markers = np.zeros(mask.shape, dtype=np.int32)
    next_id = 1
    for index, bounds in enumerate(ndi.find_objects(plateaus), 1):
        if bounds is None:
            continue
        ys, xs = np.nonzero(plateaus[bounds] == index)
        center = np.array([ys.mean(), xs.mean()])
        choice = int(np.argmin((ys-center[0])**2 + (xs-center[1])**2))
        markers[ys[choice]+bounds[0].start, xs[choice]+bounds[1].start] = next_id
        next_id += 1
    # Each foreground component keeps a seed even if a configured peak-height
    # threshold is larger than that component. Size filtering remains explicit.
    components, _ = ndi.label(mask)
    for index, bounds in enumerate(ndi.find_objects(components), 1):
        if bounds is None:
            continue
        component = components[bounds] == index
        if not np.any(markers[bounds][component]):
            local = np.where(component, distance[bounds], -1)
            y, x = np.unravel_index(np.argmax(local), local.shape)
            markers[y+bounds[0].start, x+bounds[1].start] = next_id
            next_id += 1
    return distance, markers


def _cellpose_configuration(settings):
    """Shared exact version/path/hash declaration guard; no model construction."""
    if settings.get("expected_version", CELLPOSE_VERSION) != CELLPOSE_VERSION:
        raise SegmentationBackendUnavailable("Only Cellpose4.0.6 is reviewed by this adapter")
    supplied_path = settings.get("weights_path")
    expected_hash = settings.get("weights_sha256")
    if not isinstance(supplied_path, str) or not supplied_path.strip():
        raise SegmentationBackendUnavailable("Configure an existing local cpsam weights_path")
    if not isinstance(expected_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
        raise SegmentationBackendUnavailable("Configure the exact local weights_sha256")
    path = Path(supplied_path)
    if not path.is_absolute() or path.is_symlink():
        raise SegmentationBackendUnavailable("Weights must be an absolute regular file, not a symlink")
    try:
        installed = importlib.metadata.version("cellpose")
    except importlib.metadata.PackageNotFoundError as exc:
        raise SegmentationBackendUnavailable("Cellpose4.0.6 is not installed") from exc
    if installed != CELLPOSE_VERSION:
        raise SegmentationBackendUnavailable(f"Expected Cellpose4.0.6, found {installed}")
    return path, expected_hash, installed


def _cellpose(image, settings):
    """Pinned optional backend. Missing local weights are not a download request."""
    path, expected_hash, installed = _cellpose_configuration(settings)
    parameters = {"batch_size": 1, "channel_axis": None, "z_axis": None,
        "normalize": _boolean(settings.get("normalize", True), "normalize"), "diameter": settings.get("diameter_px"),
        "flow_threshold": _number(settings.get("flow_threshold", .4), "flow_threshold", minimum=0),
        "cellprob_threshold": _number(settings.get("cellprob_threshold", 0), "cellprob_threshold"),
        "do_3D": False, "min_size": _number(settings.get("model_min_size_px", 15), "model_min_size_px", minimum=1, integer=True),
        "max_size_fraction": _number(settings.get("model_max_size_fraction", .4), "model_max_size_fraction", minimum=0),
        "bsize": _number(settings.get("model_bsize", 256), "model_bsize", minimum=1, integer=True)}
    if parameters["max_size_fraction"] > 1 or parameters["max_size_fraction"] == 0:
        raise ValueError("model_max_size_fraction must be in(0,1]")
    if parameters["diameter"] is not None:
        parameters["diameter"] = _number(parameters["diameter"], "diameter_px", minimum=np.finfo(float).eps)
    gpu = _boolean(settings.get("gpu", False), "gpu")
    bfloat = _boolean(settings.get("use_bfloat16", False), "use_bfloat16")
    global _CELLPOSE_CACHE_PID
    if _CELLPOSE_CACHE_PID != os.getpid():
        _CELLPOSE_CACHE.clear()
        _CELLPOSE_CACHE_PID = os.getpid()
    key = (str(path), expected_hash, installed, gpu, bfloat)
    cached = _CELLPOSE_CACHE.get(key)
    reused = cached is not None
    current = _weights_state(path)
    if cached is not None:
        model, verified_state = cached
        if current != verified_state:
            # Keep the old entry as a refusal marker: restarting/reconfiguring
            # the worker, rather than silently reloading changed weights, is required.
            raise SegmentationBackendUnavailable("Cached weights changed since verification")
        _verify_weights_content(path, expected_hash, verified_state,
                                "Cached weights changed since verification")
    else:
        _verify_weights_content(path, expected_hash, current, "Local weights SHA256 mismatch or changed during verification")
        from cellpose import models
        model = models.CellposeModel(pretrained_model=str(path), gpu=gpu, use_bfloat16=bfloat)
        _verify_weights_content(path, expected_hash, current, "Weights changed during model loading")
        verified_state = current
        _CELLPOSE_CACHE[key] = (model, verified_state)
    # Pass just YX nuclear pixels. The deprecated channels argument is ignored
    # by4.0.6 and therefore cannot protect against accidental reporter input.
    if _weights_state(path) != verified_state:
        raise SegmentationBackendUnavailable("Weights changed before model evaluation")
    try:
        masks, _flows, _styles = model.eval(np.array(image, copy=True), **parameters)
    finally:
        _verify_weights_content(path, expected_hash, verified_state,
                                "Weights changed during model evaluation")
    masks = _validated_labels(masks)
    if masks.shape != image.shape:
        raise ValueError("Cellpose returned labels with a different YX shape")
    return masks, {"cellpose_version": installed, "weights_sha256": expected_hash,
                   "weights_origin": "USER_CONFIGURED_LOCAL_SHA_BOUND; upstream_model_identity_not_certified",
                   "gpu_requested": gpu, "actual_device": str(getattr(model, "device", "UNREPORTED")),
                   "use_bfloat16": bfloat, "eval_parameters": parameters,
                   "model_cache_reused": reused,
                   "weights_content_verification": "streamed_sha256_before_and_after_every_evaluation",
                   "weights_stat_fields": ["device", "inode", "size", "mtime_ns", "ctime_ns"],
                   "weights_stat": list(verified_state)}


def _weights_state(path):
    """Metadata guard supplements content hashing; it cannot establish integrity."""
    try:
        value = path.lstat()
    except OSError as exc:
        raise SegmentationBackendUnavailable("Configured local weights are unavailable") from exc
    if not stat.S_ISREG(value.st_mode):
        raise SegmentationBackendUnavailable("Weights must remain a regular non-symlink file")
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def _verify_weights_content(path, expected_hash, expected_state, failure_message):
    """Read all weight bytes even on a model-cache hit.

    Filesystem metadata can remain unchanged after a write. This conservative
    experimental route therefore caches the model, never the content check.
    Repeated large-file I/O has not been benchmarked for full-scale inference.
    """
    if _weights_state(path) != expected_state:
        raise SegmentationBackendUnavailable(failure_message)
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(8*1024*1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise SegmentationBackendUnavailable(failure_message) from exc
    if _weights_state(path) != expected_state or digest.hexdigest() != expected_hash:
        raise SegmentationBackendUnavailable(failure_message)


def segment_nuclei(image, settings: dict) -> tuple[np.ndarray, dict]:
    """Segment all eligible 488 nuclei in one YX frame, returning integer labels.

    Labels are candidates; detector completeness/accuracy require independent
    validation. Size/border exclusions are recorded and never depend on561.
    """
    _settings_contract(settings)
    raw = _image(image)
    original_image_sha = segmentation_array_sha256(raw)
    config = dict(BASELINE_DEFAULTS)
    config.update(settings)
    for key in settings:
        if any(token in key.lower() for token in ("mcherry", "reporter", "future", "fate", "death")) or key in {"561", "red"}:
            raise ValueError("Segmentation settings cannot contain reporter or future-outcome information")
    minimum = _number(config["min_area_px"], "min_area_px", minimum=1, integer=True)
    maximum = config["max_area_px"]
    if maximum is not None:
        maximum = _number(maximum, "max_area_px", minimum=minimum, integer=True)
    backend = config["backend"]
    for key in ("deblend", "fill_holes", "exclude_border"):
        config[key] = _boolean(config[key], key)
    details = {}
    threshold = None
    if backend == "baseline":
        sigma = _number(config["gaussian_sigma_px"], "gaussian_sigma_px", minimum=0)
        smooth = ndi.gaussian_filter(raw.astype(np.float64), sigma=sigma)
        method = config["threshold_method"]
        if method == "otsu":
            threshold = float(threshold_otsu(smooth))
        elif method == "absolute":
            threshold = _number(config.get("threshold"), "threshold")
        else:
            raise ValueError("threshold_method must be otsu or absolute")
        foreground = smooth > threshold
        radius = _number(config["closing_radius_px"], "closing_radius_px", minimum=0, integer=True)
        if radius:
            foreground = ndi.binary_closing(foreground, structure=_disk(radius))
        if config["fill_holes"]:
            foreground = ndi.binary_fill_holes(foreground)
        if config["deblend"] and foreground.any():
            distance, markers = _markers(foreground,
                _number(config["peak_min_distance_px"], "peak_min_distance_px", minimum=1, integer=True),
                _number(config["peak_min_height_px"], "peak_min_height_px", minimum=0))
            labels = watershed(-distance, markers=markers, mask=foreground)
            details["marker_count"] = int(markers.max())
        else:
            labels, _ = ndi.label(foreground)
            details["marker_count"] = None
    elif backend == "cellpose_sam":
        labels, details = _cellpose(raw, config)
    else:
        raise SegmentationBackendUnavailable(f"Unknown backend {backend!r}; no fallback performed")
    labels = _validated_labels(labels)
    detections = detections_from_labels(labels)
    compact, original_ids = _compact(labels)
    remapping = np.zeros(len(original_ids), dtype=np.uint32)
    removed = {"small": 0, "large": 0, "border": 0}
    next_label = 1
    for index, detection in enumerate(detections, 1):
        if detection.area_px < minimum:
            removed["small"] += 1
        elif maximum is not None and detection.area_px > maximum:
            removed["large"] += 1
        elif config["exclude_border"] and "touches_border" in detection.flags:
            removed["border"] += 1
        else:
            remapping[index] = next_label
            next_label += 1
    output = remapping[compact]
    if segmentation_array_sha256(raw) != original_image_sha:
        raise ValueError("Nuclear segmentation changed the quantitative input image")
    # Bytes-backed output cannot be made writable by toggling NumPy flags.
    output = np.frombuffer(output.tobytes(order="C"), dtype=output.dtype).reshape(output.shape)
    binding = NuclearMaskBinding(image_array_sha256=original_image_sha,
        mask_array_sha256=segmentation_array_sha256(output), image_shape_yx=tuple(raw.shape),
        image_dtype=str(raw.dtype), mask_dtype=str(output.dtype))
    metrics = {"backend": backend, "status": "CANDIDATES" if next_label > 1 else "NO_CANDIDATES",
        "identity_channel": "488", "image_shape_yx": list(raw.shape), "input_dtype": str(raw.dtype),
        "coordinate_frame": "raw",
        "mask_binding": asdict(binding),
        "threshold_value": threshold, "threshold_units": "488 input intensity units",
        "pre_filter_count": len(detections), "nuclei_count": next_label-1,
        "removed_counts": removed, "resolved_settings": config, "backend_details": details,
        "reporter_used": False, "biological_identity_or_fate_validated": False,
        "population_scope": "All retained nuclear candidates; not a proven complete census"}
    return output, metrics
