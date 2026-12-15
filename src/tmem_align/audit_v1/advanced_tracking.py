"""Additive centroid-only diagnostics for synthetic sparse v1 receipts."""

import math
from collections import defaultdict
from itertools import combinations
from statistics import median
from time import perf_counter

from . import longitudinal_diagnostics as legacy
from . import sparse_tracking_benchmark as sparse

DAYS = sparse.DAYS
METHODS = ("B", "C", "C_PLUS", "D", "U", "C_PLUS_NO_TEMPORAL", "C_PLUS_NO_REGISTRATION")
OPTIONS = {
    "distance_px": 60.0,
    "neighborhood_count": 6,
    "vector_residual_px": legacy.RESIDUAL_PX,
    "min_vector_matches": 2,
    "density_penalty": 0.3,
    "margin": 0.08,
    "alternative_limit": 4,
    "dispersion_neighborhood_px": 60.0,
    "dispersion_anchor_gate_px": 15.0,
    "dispersion_anchor_margin_px": 0.5,
    "dispersion_min_anchors": 4,
    "dispersion_cap_px": 10.0,
    "dispersion_unknown_proxy_px": 2.0,
    "max_detections": 48,
    "constellation_neighbors": 4,
    "constellation_descriptor_tolerance": 0.075,
    "constellation_hypotheses": 80,
    "constellation_inlier_px": 5.0,
    "constellation_min_inliers": 4,
    "constellation_triangle_min_abs_sine": 0.12,
    "constellation_neighbor_tie_tolerance": 1e-8,
    "constellation_hypothesis_round_decimals": 3,
    "constellation_min_span_px": 12.0,
    "constellation_target_margin_px": 0.7,
    "constellation_competitor_inlier_difference": 1,
    "constellation_competitor_residual_margin_px": 0.7,
    "min_scale": 0.8,
    "max_scale": 1.25,
    "uncertainty_min_support": 3,
    "uncertainty_margin": 0.15,
    "uncertainty_low_min_agreeing_arms": 2,
}


def _point(d):
    return complex(d["x_px"], d["y_px"])


def _nearest(rows, margin):
    ordered = sorted(rows, key=lambda x: (x[0], x[1]))
    if not ordered or (len(ordered) > 1 and ordered[1][0] - ordered[0][0] <= margin):
        return None
    return ordered[0]


def _result(status, reason, target=None, **kwargs):
    return {"status": status, "reason": reason, "target": target, **kwargs}


def _offsets(points):
    out = {}
    for key, z in points.items():
        vectors = sorted(
            {p - z for p in points.values() if 0 < abs(p - z) <= OPTIONS["distance_px"]},
            key=lambda v: (abs(v), v.real, v.imag),
        )
        cap = OPTIONS["neighborhood_count"]
        if len(vectors) > cap and math.isclose(abs(vectors[cap - 1]), abs(vectors[cap])):
            out[key] = None
        else:
            out[key] = vectors[:cap]
    return out


def _dispersion(z, left, right):
    margin = OPTIONS["dispersion_anchor_margin_px"]
    nearest = {
        k: _nearest([(abs(v - q), t) for t, q in right.items()], margin) for k, v in left.items()
    }
    offsets = []
    for k, best in nearest.items():
        if (
            abs(left[k] - z) > OPTIONS["dispersion_neighborhood_px"]
            or best is None
            or best[0] > OPTIONS["dispersion_anchor_gate_px"]
        ):
            continue
        t = best[1]
        reverse = _nearest([(abs(v - right[t]), s) for s, v in left.items()], margin)
        if reverse is not None and reverse[1] == k:
            offsets.append(right[t] - left[k])
    if len(offsets) < OPTIONS["dispersion_min_anchors"]:
        return None
    center = complex(median(v.real for v in offsets), median(v.imag for v in offsets))
    return min(OPTIONS["dispersion_cap_px"], median(abs(v - center) for v in offsets))


def neighborhood(left, right, *, registration=True):
    """Reciprocal vector support, density and bounded local residual dispersion."""
    if max(len(left), len(right)) > OPTIONS["max_detections"]:
        return {k: _result("NOT_EVALUATED", "COMPUTE_CAP") for k in left}
    av, bv = _offsets(left), _offsets(right)
    costs, reverse = defaultdict(list), defaultdict(list)
    in_gate = defaultdict(int)
    for a, z in left.items():
        sigma = _dispersion(z, left, right) if registration else None
        for b, q in right.items():
            distance = abs(z - q)
            if distance > OPTIONS["distance_px"]:
                continue
            in_gate[a] += 1
            support, residual, _ = legacy._support(
                [(v.real, v.imag) for v in av[a]] if av[a] is not None else None,
                [(v.real, v.imag) for v in bv[b]] if bv[b] is not None else None,
            )
            if support < OPTIONS["min_vector_matches"]:
                continue
            capacity = max(len(av[a]), len(bv[b]))
            density = abs(len(av[a]) - len(bv[b])) / capacity
            score = (
                residual / OPTIONS["vector_residual_px"]
                + distance / OPTIONS["distance_px"]
                + (1 - support / capacity)
                + OPTIONS["density_penalty"] * density
                + (
                    distance
                    / OPTIONS["distance_px"]
                    * (
                        (sigma if sigma is not None else OPTIONS["dispersion_unknown_proxy_px"])
                        / OPTIONS["dispersion_cap_px"]
                    )
                    if registration
                    else 0
                )
            )
            details = {
                "target": b,
                "support": support,
                "residual_px": residual,
                "distance_px": distance,
                "density_penalty": density,
                "cost": score,
                "registration_dispersion_px": sigma,
            }
            costs[a].append((score, b, details))
            reverse[b].append((score, a))
    out = {}
    for a in left:
        ranked = sorted(costs[a], key=lambda row: (row[0], row[1]))
        best = _nearest(ranked, OPTIONS["margin"])
        details = {
            "alternatives": [v[2] for v in ranked[: OPTIONS["alternative_limit"]]],
            "candidate_count": in_gate[a],
        }
        if best is None:
            status = "ABSTAINED" if in_gate[a] else "NO_CANDIDATE"
            out[a] = _result(
                status,
                "INSUFFICIENT_OR_TIED_NEIGHBORHOOD" if in_gate[a] else "OUTSIDE_GATE",
                **details,
            )
            continue
        back = _nearest(reverse[best[1]], OPTIONS["margin"])
        if back is None or back[1] != a:
            out[a] = _result("ABSTAINED", "REVERSE_COMPETITION", **details)
        else:
            margin = ranked[1][0] - best[0] if len(ranked) > 1 else None
            out[a] = _result(
                "PROPOSED",
                "RECIPROCAL_DENSITY_AWARE_NEIGHBORHOOD",
                best[1],
                margin=margin,
                **details,
            )
    return out


def _triangles(points):
    for a, z in points.items():
        nearest = sorted(
            ((abs(v - z), v.real, v.imag, k) for k, v in points.items() if v != z),
        )[: OPTIONS["constellation_neighbors"]]
        for x, y in combinations(nearest, 2):
            if math.isclose(x[0], y[0], abs_tol=OPTIONS["constellation_neighbor_tie_tolerance"]):
                continue
            b, c = x[-1], y[-1]
            u, v = points[b] - z, points[c] - z
            area = (u.conjugate() * v).imag / (abs(u) * abs(v))
            if abs(area) < OPTIONS["constellation_triangle_min_abs_sine"]:
                continue
            sizes = sorted((abs(u), abs(v), abs(u - v)))
            yield (sizes[0] / sizes[2], sizes[1] / sizes[2], area > 0), (a, b, c)


def _inliers(left, right, scale, offset):
    margin = OPTIONS["constellation_target_margin_px"]
    mapped = {a: scale * p + offset for a, p in left.items()}
    distances = {a: [(abs(q - v), b) for b, v in right.items()] for a, q in mapped.items()}
    reverse = {
        b: _nearest([(abs(q - v), a) for a, q in mapped.items()], margin) for b, v in right.items()
    }
    links = {}
    for a, ds in distances.items():
        hit = _nearest(ds, margin)
        if hit and hit[0] <= OPTIONS["constellation_inlier_px"]:
            residual, b = hit
            if reverse[b] and reverse[b][1] == a:
                links[a] = (b, residual)
    return links


def constellation(left, right):
    """Bounded deterministic similarity consensus; no registration is rewritten."""
    if max(len(left), len(right)) > OPTIONS["max_detections"]:
        return {k: _result("NOT_EVALUATED", "COMPUTE_CAP") for k in left}
    candidates = []
    tolerance = OPTIONS["constellation_descriptor_tolerance"]
    right_triangles = list(_triangles(right))
    for x, a in _triangles(left):
        for y, b in right_triangles:
            if x[2] != y[2]:
                continue
            error = math.hypot(x[0] - y[0], x[1] - y[1])
            if error > tolerance:
                continue
            p, q, r = (left[k] for k in a)
            u, v, w = (right[k] for k in b)
            scale = (v - u) / (q - p)
            offset = u - scale * p
            if (
                OPTIONS["min_scale"] <= abs(scale) <= OPTIONS["max_scale"]
                and abs(scale * r + offset - w) <= OPTIONS["constellation_inlier_px"]
            ):
                candidates.append((error, scale.real, scale.imag, offset.real, offset.imag))
    models = {}
    seen = set()
    for _, a, b, x, y in sorted(candidates):
        model = tuple(
            round(v, OPTIONS["constellation_hypothesis_round_decimals"]) for v in (a, b, x, y)
        )
        if model in seen:
            continue
        if len(seen) == OPTIONS["constellation_hypotheses"]:
            break
        seen.add(model)
        links = _inliers(left, right, complex(a, b), complex(x, y))
        if len(links) < OPTIONS["constellation_min_inliers"]:
            continue
        positions = [left[k] for k in links]
        if (
            max(abs(p - q) for p, q in combinations(positions, 2))
            < OPTIONS["constellation_min_span_px"]
        ):
            continue
        key = tuple(sorted((k, v[0]) for k, v in links.items()))
        residual = sum(v[1] for v in links.values()) / len(links)
        if key not in models or residual < models[key][0]:
            models[key] = (residual, links, (a, b, x, y))
    ranked = sorted(models.items(), key=lambda item: (-len(item[0]), item[1][0], item[0]))
    cap_reached = len(seen) == OPTIONS["constellation_hypotheses"]
    if not ranked:
        reason = "NO_SUPPORTED_CONSTELLATION" if right else "OBSERVED_EMPTY"
        return {
            k: _result(
                "ABSTAINED" if right else "NO_CANDIDATE",
                reason,
                hypotheses=len(seen),
                hypothesis_cap_reached=cap_reached,
            )
            for k in left
        }
    best_key, (residual, links, model) = ranked[0]
    competing = [
        dict(key)
        for key, (error, _, _) in ranked[1:]
        if len(key) >= len(best_key) - OPTIONS["constellation_competitor_inlier_difference"]
        and error <= residual + OPTIONS["constellation_competitor_residual_margin_px"]
    ]
    out = {}
    for k in left:
        meta = {
            "inliers": len(links),
            "model_residual_px": residual,
            "hypotheses": len(seen),
            "hypothesis_cap_reached": cap_reached,
            "similarity_scale_re_im_translation_xy": list(model),
        }
        if k not in links:
            out[k] = _result("ABSTAINED", "NO_RECIPROCAL_GEOMETRIC_INLIER", **meta)
        elif any(alternative.get(k) != links[k][0] for alternative in competing):
            out[k] = _result(
                "ABSTAINED",
                "COMPETING_CONSTELLATION_MODELS",
                alternatives=sorted({m[k] for m in competing if k in m})[
                    : OPTIONS["alternative_limit"]
                ],
                **meta,
            )
        else:
            t, distance = links[k]
            out[k] = _result(
                "PROPOSED", "RECIPROCAL_CONSTELLATION_INLIER", t, residual_px=distance, **meta
            )
    return out


def temporal_veto(rows, skip, *, source="C_PLUS_NO_TEMPORAL", output="C_PLUS"):
    """A supported independent D skip prediction can veto, never add, edges."""
    keyed = {(r["well"], r["site_or_scope"], r["from_day"], r["from_detection"]): r for r in rows}
    veto = {}
    for key, first in keyed.items():
        a = first["arms"][source]
        if a["status"] != "PROPOSED":
            continue
        second = keyed.get((*key[:2], first["to_day"], a["target"]))
        if second is None:
            continue
        b = second["arms"][source]
        direct = skip.get(key)
        if (
            b["status"] == "PROPOSED"
            and direct
            and direct["status"] == "PROPOSED"
            and direct.get("inliers", 0) >= OPTIONS["constellation_min_inliers"]
            and direct["target"] != b["target"]
        ):
            veto[key] = {"expected_skip_target": direct["target"], "chained_target": b["target"]}
    for key, row in keyed.items():
        outcome = dict(row["arms"][source])
        if key in veto:
            outcome.update(
                status="ABSTAINED",
                reason="CONTRADICTORY_THREE_VISIT_EVIDENCE",
                withheld_target=outcome["target"],
                target=None,
                temporal_evidence=veto[key],
            )
        row["arms"][output] = outcome


def uncertainty(row):
    arm = dict(row["arms"]["C_PLUS"])
    if arm["status"] != "PROPOSED":
        return {**arm, "uncertainty": "NOT_SCORED"}
    supporting = [m for m in ("B", "C", "D") if row["arms"][m]["status"] == "PROPOSED"]
    agreeing = sum(row["arms"][m]["target"] == arm["target"] for m in supporting)
    conflicting = len(supporting) - agreeing
    details = arm["alternatives"][0]
    margin = arm["margin"]
    if (
        conflicting
        or agreeing == 0
        or details["support"] < OPTIONS["uncertainty_min_support"]
        or (margin is not None and margin < OPTIONS["uncertainty_margin"])
    ):
        return {
            **arm,
            "status": "ABSTAINED",
            "reason": "UNCALIBRATED_UNCERTAINTY_GATE",
            "withheld_target": arm["target"],
            "target": None,
            "uncertainty": "HIGH",
            "agreement_count": agreeing,
            "conflict_count": conflicting,
        }
    return {
        **arm,
        "uncertainty": "LOW"
        if agreeing >= OPTIONS["uncertainty_low_min_agreeing_arms"]
        and details["registration_dispersion_px"] is not None
        else "MODERATE",
        "agreement_count": agreeing,
        "conflict_count": conflicting,
    }


def evaluate(document, *, timings=None):
    """Match validated synthetic centroids only. No truth, scores, masks or source I/O."""
    if not isinstance(document, dict) or document.get("evidence_type") != "SOFTWARE_FIXTURE_ONLY":
        raise ValueError("Authentic execution blocked: require SOFTWARE_FIXTURE_ONLY")
    times = defaultdict(float)
    start = perf_counter()
    base = sparse.compare(
        document, max_distance_px=legacy.DISTANCE_PX, ambiguity_margin_px=legacy.AMBIGUITY_PX
    )
    groups = base["input_groups"]
    rows = list(legacy._anchor_rows(base, groups))
    times["B_AND_C_SHARED"] += perf_counter() - start
    frames = {}
    for group in groups:
        for frame in group["frames"]:
            if frame["status"] == "observed" and frame["registration_qc"] == "pass":
                frames[group["well"], group["site_or_scope"], frame["day"]] = {
                    d["detection_id"]: _point(d) for d in frame["detections"] if d["qc"] == "pass"
                }
    pair_outputs = {}
    skip = {}
    for row in rows:
        scope = row["well"], row["site_or_scope"]
        k = (*scope, row["from_day"])
        right_key = (*scope, row["to_day"])
        anchor = row["from_detection"]
        if row["shared_qc"] and k not in pair_outputs:
            a, b = frames[k], frames[right_key]
            outputs = {}
            for name, method in (
                ("C_PLUS_NO_TEMPORAL", neighborhood),
                ("C_PLUS_NO_REGISTRATION", lambda p, q: neighborhood(p, q, registration=False)),
                ("D", constellation),
            ):
                start = perf_counter()
                outputs[name] = method(a, b)
                times[name] += perf_counter() - start
            pair_outputs[k] = outputs
            i = DAYS.index(row["from_day"])
            if i + 2 < len(DAYS) and (*scope, DAYS[i + 2]) in frames:
                start = perf_counter()
                direct = constellation(a, frames[(*scope, DAYS[i + 2])])
                times["TEMPORAL_SKIP_CHECK"] += perf_counter() - start
                skip.update({(*k, node): value for node, value in direct.items()})
        for name in ("C_PLUS_NO_TEMPORAL", "C_PLUS_NO_REGISTRATION", "D"):
            row["arms"][name] = (
                pair_outputs[k][name][anchor]
                if row["shared_qc"]
                else _result("BLOCKED", row["arms"]["B"]["reason"])
            )
    start = perf_counter()
    temporal_veto(rows, skip)
    temporal_veto(rows, skip, source="C_PLUS_NO_REGISTRATION", output="C_PLUS_NO_REGISTRATION")
    times["TEMPORAL_VETO"] += perf_counter() - start
    for row in rows:
        row["arms"]["U"] = uncertainty(row)
        for name in METHODS[2:]:
            d = row["arms"][name]
            d["comparable"] = row["shared_qc"] and d["status"] in legacy.DETERMINATE
    times["UNCERTAINTY"] += perf_counter() - start
    graphs = {}
    # Reuse unchanged legacy graph ownership/collision behavior for every added arm.
    for method in METHODS:
        copied = [
            {
                **row,
                "arms": {
                    "A": {"status": "UNAVAILABLE", "comparable": False},
                    "B": row["arms"][method],
                    "C": dict(row["arms"][method]),
                },
            }
            for row in rows
        ]
        graphs[method] = legacy._graph(groups, copied)["B"]
    if timings is not None:
        timings.update(times)
    return {
        "evidence_type": "SOFTWARE_FIXTURE_ONLY",
        "authentic_comparison": "NOT_EVALUATED",
        "production": "NOT_EVALUATED",
        "population_sha256": base["population_sha256"],
        "sources": base["sources"],
        "groups": groups,
        "visits": list(legacy._visit_rows(groups)),
        "links": rows,
        "graph": graphs,
        "methods": list(METHODS),
        "options": dict(OPTIONS),
    }
