"""Reporter measurements in nuclear and explicitly limited perinuclear regions.

These regions are not whole cells. Rings never overwrite another nucleus;
multiply claimed ring pixels and ambiguous puncta are excluded and reported.
All intensity operations use copies. Background subtraction retains negatives.
"""
from __future__ import annotations

import math

import numpy as np
from scipy import ndimage as ndi

from .segmentation import _boolean, _image, _number, _validated_labels, detections_from_labels

DEFAULTS = {
    "background_method": "global_median", "background_exclusion_radius_px": 2,
    "perinuclear_inner_radius_px": 1, "perinuclear_outer_radius_px": 5,
    "puncta_method": "none", "puncta_min_area_px": 1, "puncta_max_area_px": None,
}


def _expanded_bbox(bounds, pad, shape):
    y0, x0, y1, x1 = bounds
    return (slice(max(0, y0-pad), min(shape[0], y1+pad)),
            slice(max(0, x0-pad), min(shape[1], x1+pad)))


def _stats(values, background):
    if values.size == 0:
        return {"raw_mean": None, "raw_sum": None, "corrected_mean": None, "corrected_sum": None}
    raw_mean, raw_sum = float(np.mean(values)), float(np.sum(values, dtype=np.float64))
    return {"raw_mean": raw_mean, "raw_sum": raw_sum,
            "corrected_mean": None if background is None else raw_mean-background,
            "corrected_sum": None if background is None else raw_sum-background*values.size}


def _puncta_response(image, config):
    method = config["puncta_method"]
    if method == "none":
        return None
    threshold = _number(config.get("puncta_threshold"), "puncta_threshold", minimum=0)
    if method == "tophat":
        radius = _number(config.get("puncta_radius_px", 2), "puncta_radius_px", minimum=1, integer=True)
        y, x = np.ogrid[-radius:radius+1, -radius:radius+1]
        response = ndi.white_tophat(image, footprint=y*y+x*x <= radius*radius)
    elif method == "dog":
        low = _number(config.get("puncta_sigma_low_px", 1), "puncta_sigma_low_px", minimum=np.finfo(float).eps)
        high = _number(config.get("puncta_sigma_high_px", 2), "puncta_sigma_high_px", minimum=np.finfo(float).eps)
        if high <= low:
            raise ValueError("puncta_sigma_high_px must exceed puncta_sigma_low_px")
        response = ndi.gaussian_filter(image, low) - ndi.gaussian_filter(image, high)
    else:
        raise ValueError("puncta_method must be none, tophat or dog")
    spots, _ = ndi.label(response > threshold)
    minimum = _number(config["puncta_min_area_px"], "puncta_min_area_px", minimum=1, integer=True)
    maximum = config["puncta_max_area_px"]
    if maximum is not None:
        maximum = _number(maximum, "puncta_max_area_px", minimum=minimum, integer=True)
    sizes = np.bincount(spots.ravel())
    keep = sizes >= minimum
    if maximum is not None:
        keep &= sizes <= maximum
    keep[0] = False
    return np.where(keep[spots], spots, 0).astype(np.int32)


def _partition_signal(image, region, spots, objects, background, prefix):
    """Partition one measured region; ambiguous spot pixels are never diffuse.

    Corrected intensity fractions are signed ratios, not probabilities. Negative
    diffuse signal can put them outside[0,1]; retain that result with a QC flag.
    """
    flags = []
    result = {}
    if spots is None:
        for key in ("diffuse_area_px", "puncta_area_px", "uncertain_puncta_area_px",
                    "uncertain_puncta_count",
                    "puncta_raw_intensity_fraction", "puncta_corrected_intensity_fraction",
                    "uncertain_puncta_raw_intensity_fraction", "uncertain_puncta_corrected_intensity_fraction"):
            result[prefix+"_"+key] = None
        for part in ("diffuse", "uncertain_puncta"):
            for key in ("raw_mean", "raw_sum", "corrected_mean", "corrected_sum"):
                result[prefix+"_"+part+"_"+key] = None
        return result, flags
    ids = [obj["id"] for obj in objects]
    confident = region & np.isin(spots, ids)
    uncertain = region & (spots > 0) & ~confident
    diffuse = region & (spots == 0)
    total = _stats(image[region], background)
    parts = {"diffuse": diffuse, "puncta": confident, "uncertain_puncta": uncertain}
    for part, mask in parts.items():
        result[prefix+"_"+part+"_area_px"] = int(mask.sum())
        # Empty, enabled compartments contribute zero to sums/conservation;
        # their means remain undefined. Disabled detection stays None above.
        values = image[mask]
        stats = _stats(values, background)
        if not values.size:
            stats.update(raw_sum=0.0, corrected_sum=None if background is None else 0.0)
        if part != "puncta":
            result.update({prefix+"_"+part+"_"+key: value for key, value in stats.items()})
        if part == "uncertain_puncta":
            result[prefix+"_uncertain_puncta_count"] = int(len(np.unique(spots[mask]))) if mask.any() else 0
        if part == "diffuse":
            continue
        for kind in ("raw", "corrected"):
            numerator, denominator = stats[kind+"_sum"], total[kind+"_sum"]
            fraction = None
            if numerator is None or denominator is None:
                flags.append(prefix+"_"+part+"_"+kind+"_fraction_background_or_region_unavailable")
            elif denominator <= 0:
                flags.append(prefix+"_"+part+"_"+kind+"_fraction_nonpositive_denominator")
            else:
                fraction = float(numerator/denominator)
                if fraction < 0 or fraction > 1:
                    flags.append(prefix+"_"+part+"_"+kind+"_fraction_outside_0_1")
            result[prefix+"_"+part+"_"+kind+"_intensity_fraction"] = fraction
    return result, flags


def measure_regions(red, labels, settings: dict, *, record_support=None) -> list[dict]:
    """Measure every nuclear label, including dim-red and red-negative nuclei.

    `reference_threshold`, if present, must be externally fixed. It classifies
    an output measurement only and never changes a detection or association.
    No frame sequence, future outcome or fate information is accepted.
    An optional observer receives copies of the actual computational supports.
    """
    allowed=set(DEFAULTS)|{'background_value','allow_negative_raw','puncta_threshold','puncta_radius_px',
        'puncta_sigma_low_px','puncta_sigma_high_px','saturation_value','reference_threshold',
        'reference_metric','reference_definition','acquisition_qc_flags','acquisition_qc_status'}
    if not isinstance(settings,dict) or any(not isinstance(k,str) for k in settings):
        raise ValueError('Unknown reporter measurement parameter; fix the configuration rather than silently using a default')
    if any(any(token in k.lower() for token in ('future','fate','death')) for k in settings):
        raise ValueError('Measurement settings cannot consult future outcomes or fate')
    if set(settings)-allowed:
        raise ValueError('Unknown reporter measurement parameter; fix the configuration rather than silently using a default')
    config = dict(DEFAULTS)
    config.update(settings)
    for key in settings:
        if any(token in key.lower() for token in ("future", "fate", "death")):
            raise ValueError("Measurement settings cannot consult future outcomes or fate")
    raw = _image(red, allow_negative=_boolean(config.get("allow_negative_raw", False), "allow_negative_raw"))
    label_array = _validated_labels(labels)
    if raw.shape != label_array.shape:
        raise ValueError("Reporter and nuclear labels must share the exact YX shape")
    image = raw.astype(np.float64, copy=True)
    detections = detections_from_labels(label_array)
    # Validate settings even for an empty nuclear roster. Empty frames must not
    # silently admit a configuration that fails only when a later nucleus appears.
    inner = _number(config["perinuclear_inner_radius_px"], "perinuclear_inner_radius_px", minimum=0)
    outer = _number(config["perinuclear_outer_radius_px"], "perinuclear_outer_radius_px", minimum=0)
    if outer <= inner:
        raise ValueError("Perinuclear outer radius must exceed inner radius")
    exclusion = _number(config["background_exclusion_radius_px"], "background_exclusion_radius_px", minimum=0)
    method = config["background_method"]
    if method == "constant":
        background = _number(config.get("background_value"), "background_value")
        background_count = 0
    elif method == "global_median":
        background_mask = ndi.distance_transform_edt(label_array == 0) > exclusion
        samples = image[background_mask]
        background = float(np.median(samples)) if samples.size else None
        background_count = int(samples.size)
    else:
        raise ValueError("background_method must be global_median or constant")
    saturation = config.get("saturation_value")
    saturation_source = "configured" if saturation is not None else "unknown"
    if saturation is None and raw.dtype.kind in "ui":
        saturation = float(np.iinfo(raw.dtype).max)
        saturation_source = "container_dtype_limit_not_verified_detector_bit_depth"
    if saturation is not None:
        saturation = _number(saturation, "saturation_value")
    reference = config.get("reference_threshold")
    if reference is not None:
        reference = _number(reference, "reference_threshold")
    reference_metric = config.get("reference_metric", "nuclear_corrected_mean")
    if reference_metric not in {"nuclear_raw_mean", "nuclear_corrected_mean"}:
        raise ValueError("Reference classification must use a declared nuclear mean")
    acquisition_flags = config.get("acquisition_qc_flags", [])
    if not isinstance(acquisition_flags, (list, tuple)) or any(not isinstance(flag, str) or not flag.strip() for flag in acquisition_flags):
        raise ValueError("acquisition_qc_flags must contain explicit nonempty strings")
    acquisition_status = config.get("acquisition_qc_status", "NOT_SUPPLIED")
    if acquisition_status not in {"NOT_SUPPLIED", "REVIEW_PENDING", "PASS", "FAIL", "UNCERTAIN"}:
        raise ValueError("Explicit acquisition_qc_status required")

    # Local patches avoid allocating one full-frame ring mask for every nucleus.
    rings = {}
    claims = np.zeros(label_array.shape, dtype=np.uint32)
    pad = int(math.ceil(outer))
    for detection in detections:
        bounds = _expanded_bbox(detection.bbox_yxyx, pad, label_array.shape)
        local_labels = label_array[bounds]
        distances = ndi.distance_transform_edt(local_labels != detection.label)
        ring = (distances > inner) & (distances <= outer) & (local_labels == 0)
        rings[detection.label] = (bounds, ring)
        claims[bounds] += ring.astype(np.uint32)
    overlap = claims > 1
    owned_label = np.zeros(label_array.shape, dtype=np.uint64)
    for detection in detections:
        bounds, candidate = rings[detection.label]
        local = owned_label[bounds]
        local[candidate & ~overlap[bounds]] = detection.label

    if record_support is not None:
        record_support(nuclear_labels=label_array.copy(), retained_ring_labels=owned_label.copy(),
                       multiply_claimed=overlap.copy(),
                       background_sample_mask=background_mask.copy() if method == "global_median" else None)

    spots = _puncta_response(image, config)
    spot_candidates = {}
    if spots is not None:
        for detection in detections:
            bounds = _expanded_bbox(detection.bbox_yxyx, 0, label_array.shape)
            for spot_id in np.unique(spots[bounds][label_array[bounds] == detection.label]):
                if spot_id:
                    spot_candidates.setdefault(int(spot_id), set()).add(detection.label)
            bounds, candidate = rings[detection.label]
            for spot_id in np.unique(spots[bounds][candidate]):
                if spot_id:
                    spot_candidates.setdefault(int(spot_id), set()).add(detection.label)
    puncta = {d.label: {"nuclear": [], "perinuclear": [], "uncertain": []} for d in detections}
    unassigned = []
    if spots is not None:
        for spot_id, bounds in enumerate(ndi.find_objects(spots), 1):
            if bounds is None:
                continue
            component = spots[bounds] == spot_id
            candidates = spot_candidates.get(spot_id, set())
            if not candidates:
                unassigned.append(spot_id)
                continue
            owner = next(iter(candidates)) if len(candidates) == 1 else None
            nuclear = owner is not None and np.all(label_array[bounds][component] == owner)
            ring = owner is not None and np.all(owned_label[bounds][component] == owner)
            if owner is not None and (nuclear or ring):
                compartment = "nuclear" if nuclear else "perinuclear"
                values = image[bounds][component]
                puncta[owner][compartment].append({"id": spot_id, "area_px": int(component.sum()),
                    "raw_sum": float(values.sum()),
                    "corrected_sum": None if background is None else float(values.sum()-background*values.size)})
            else:
                # A spot spanning nuclei, rings, compartments or unowned space
                # remains unassigned even if a centroid lies near one nucleus.
                for candidate in candidates:
                    puncta[candidate]["uncertain"].append(spot_id)

    rows = []
    for detection in detections:
        bounds = _expanded_bbox(detection.bbox_yxyx, 0, label_array.shape)
        nuclear_mask = label_array[bounds] == detection.label
        nuclear_values = image[bounds][nuclear_mask]
        ring_bounds, candidate = rings[detection.label]
        unique = candidate & ~overlap[ring_bounds]
        ring_values = image[ring_bounds][unique]
        ambiguity = int(np.count_nonzero(candidate & overlap[ring_bounds]))
        y0, x0, y1, x1 = detection.bbox_yxyx
        truncated = y0-pad < 0 or x0-pad < 0 or y1+pad > raw.shape[0] or x1+pad > raw.shape[1]
        row = {"detection_label": detection.label, "nuclear_area_px": detection.area_px,
            "background": background, "background_method": method, "background_sample_count": background_count,
            "perinuclear_area_px": int(unique.sum()), "perinuclear_candidate_area_px": int(candidate.sum()),
            "perinuclear_ambiguous_pixels": ambiguity, "perinuclear_ownership_uncertain": ambiguity > 0,
            "perinuclear_boundary_truncated": truncated,
            "saturated": None if saturation is None else bool(np.any(nuclear_values >= saturation)),
            "saturated_pixel_count": None if saturation is None else int(np.count_nonzero(nuclear_values >= saturation)),
            "perinuclear_saturated": None if saturation is None else bool(np.any(ring_values >= saturation)),
            "saturation_value": saturation, "saturation_threshold_source": saturation_source,
            "puncta_method": config["puncta_method"], "puncta_experimental": True,
            "uncertain_puncta_ownership": None if spots is None else bool(puncta[detection.label]["uncertain"]),
            "uncertain_puncta_ids": puncta[detection.label]["uncertain"],
            "frame_unassigned_puncta_ids": unassigned,
            "whole_cell_claim": False, "measurement_region": "nuclear_and_unique_perinuclear_only",
            "nuclear_region_type": "nuclear_mask", "perinuclear_region_type": "unique_perinuclear_proxy",
            "reporter": "mCherry", "measurement_interpretation": "reporter_intensity_not_established_protein_abundance",
            "intensity_units": "original_detector_intensity_units", "area_units": "pixels",
            "puncta_detection_status": "DISABLED" if spots is None else "EXPERIMENTAL_ENABLED",
            "puncta_fraction_interpretation": "raw_fraction_and_signed_background_corrected_ratio_not_probability",
            "acquisition_qc_status": acquisition_status, "acquisition_qc_flags": list(acquisition_flags),
            "background_qc_flags": ["background_unavailable"] if background is None else [],
            "background_provenance": "externally_configured_constant" if method == "constant" else "unvalidated_global_extranuclear_median"}
        row.update({"nuclear_"+key: value for key, value in _stats(nuclear_values, background).items()})
        row.update({"perinuclear_"+key: value for key, value in _stats(ring_values, background).items()})
        for compartment in ("nuclear", "perinuclear"):
            objects = puncta[detection.label][compartment]
            row[compartment+"_puncta_count"] = None if spots is None else len(objects)
            row[compartment+"_puncta_raw_sum"] = None if spots is None else sum(obj["raw_sum"] for obj in objects)
            row[compartment+"_puncta_corrected_sum"] = None if spots is None or background is None else sum(obj["corrected_sum"] for obj in objects)
            row[compartment+"_puncta_objects"] = objects
        partition_flags = []
        for compartment, local_image, mask, local_spots in (
                ("nuclear", image[bounds], nuclear_mask, None if spots is None else spots[bounds]),
                ("perinuclear", image[ring_bounds], unique, None if spots is None else spots[ring_bounds])):
            values, local_flags = _partition_signal(local_image, mask, local_spots,
                puncta[detection.label][compartment], background, compartment)
            row.update(values)
            partition_flags.extend(local_flags)
        value = row[reference_metric]
        row["reference_class"] = "UNCLASSIFIED" if reference is None or value is None else (
            "BRIGHT" if value >= reference else "DIM_OR_NEGATIVE")
        row["reference_threshold"] = reference
        row["reference_metric"] = reference_metric
        flags = list(detection.flags)
        if background is None:
            flags.append("background_unavailable")
        if ambiguity:
            flags.append("perinuclear_overlap_excluded")
        if not unique.any():
            flags.append("no_unique_perinuclear_support")
        if truncated:
            flags.append("perinuclear_boundary_truncated")
        if row["saturated"]:
            flags.append("nuclear_saturated")
        if row["uncertain_puncta_ownership"]:
            flags.append("puncta_ownership_uncertain")
        if acquisition_status != "PASS":
            flags.append("acquisition_qc_"+acquisition_status.lower())
        row["flags"] = flags+partition_flags
        rows.append(row)
    return rows
