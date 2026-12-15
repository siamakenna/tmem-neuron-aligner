"""Shared 488-centroid diagnostic bridge and bounded affine rescue."""

from collections import Counter, defaultdict
from itertools import pairwise
from time import perf_counter

import numpy as np

from . import advanced_tracking as advanced
from . import longitudinal_diagnostics as legacy
from . import sparse_tracking_benchmark as sparse

RESCUE = "D_AFFINE_RESCUE"
METHODS = (*advanced.METHODS, RESCUE)
OPTIONS = {
    "maximum_detections": 48,
    "seed_limit": 12,
    "offset_cell_px": 7.0,
    "seed_vote_minimum": 4,
    "initial_radius_px": 18.0,
    "support_radius_px": 8.0,
    "target_radius_px": 7.0,
    "unique_margin_px": 1.4,
    "model_residual_px": 4.5,
    "minimum_support": 5,
    "minimum_overlap": 0.40,
    "minimum_span_px": 28.0,
    "maximum_spatial_condition": 6.0,
    "minimum_scale": 0.70,
    "maximum_scale": 1.40,
    "maximum_column_cosine": 0.38,
    "local_support_px": 115.0,
    "independent_support": 3,
    "support_competition_delta": 1,
    "residual_competition_px": 1.0,
}


def _points(values):
    return np.array([(p.real, p.imag) for p in values], dtype=float).reshape(-1, 2)


def _links(x, y, matrix, offset, radius):
    distance = np.linalg.norm((x @ matrix + offset)[:, None, :] - y[None, :, :], axis=2)
    ri = np.argsort(distance, axis=1, kind="stable")
    ci = np.argsort(distance, axis=0, kind="stable")
    margin = OPTIONS["unique_margin_px"]
    out = {}
    for a, row in enumerate(ri):
        b = row[0]
        if (
            distance[a, b] <= radius
            and ci[0, b] == a
            and (len(row) == 1 or distance[a, row[1]] - distance[a, b] > margin)
            and (len(ci) == 1 or distance[ci[1, b], b] - distance[a, b] > margin)
        ):
            out[a] = (int(b), float(distance[a, b]))
    return out


def _fit(x, y, links):
    if len(links) < OPTIONS["minimum_support"]:
        return None
    keys = list(links)
    src, dst = x[keys], y[[links[k][0] for k in keys]]
    center = src.mean(axis=0)
    centered = src - center
    spread = np.linalg.svd(centered, compute_uv=False)
    if (
        spread[1] <= 0
        or spread[0] / spread[1] > OPTIONS["maximum_spatial_condition"]
        or np.linalg.norm(src[:, None, :] - src[None, :, :], axis=2).max()
        < OPTIONS["minimum_span_px"]
    ):
        return None
    fit, _, rank, _ = np.linalg.lstsq(
        np.column_stack((centered, np.ones(len(src)))), dst, rcond=None
    )
    matrix, offset = fit[:2], fit[2] - center @ fit[:2]
    if rank != 3 or not np.isfinite(fit).all() or np.linalg.det(matrix) <= 0:
        return None
    scales = np.linalg.svd(matrix, compute_uv=False)
    cosine = abs(np.dot(matrix[:, 0], matrix[:, 1])) / np.prod(np.linalg.norm(matrix, axis=0))
    if (
        scales[0] > OPTIONS["maximum_scale"]
        or scales[1] < OPTIONS["minimum_scale"]
        or cosine > OPTIONS["maximum_column_cosine"]
    ):
        return None
    return matrix, offset


def _seeds(x, y, prior):
    ident, zero = np.eye(2), np.zeros(2)
    seeds = [(ident, zero)]
    if prior:
        a, b, c, d = prior
        seeds.append((np.array([[a, b], [-b, a]]), np.array([c, d])))
    bins = defaultdict(list)
    cell = OPTIONS["offset_cell_px"]
    for i, p in enumerate(x):
        for j, q in enumerate(y):
            dx, dy = q - p
            bins[(round(dx / cell), round(dy / cell))].append((i, j, dx, dy))
    modes = []
    for votes in bins.values():
        support = min(len({v[0] for v in votes}), len({v[1] for v in votes}))
        if support >= OPTIONS["seed_vote_minimum"]:
            dx, dy = np.median([v[2:] for v in votes], axis=0)
            # Offsets within one already represented translation are not separate modes.
            modes.append((-support, float(dx), float(dy)))
    for _, dx, dy in sorted(modes):
        offset = np.array([dx, dy])
        if any(np.allclose(m, ident) and np.linalg.norm(t - offset) < cell for m, t in seeds):
            continue
        if len(seeds) >= OPTIONS["seed_limit"]:
            return seeds, True
        seeds.append((ident, offset))
    return seeds, False


def _surrounded(point, other_points):
    vec = other_points - point
    length = np.linalg.norm(vec, axis=1)
    local = vec[(length > 1e-7) & (length <= OPTIONS["local_support_px"])]
    if len(local) < OPTIONS["independent_support"]:
        return False
    angles = np.sort(np.arctan2(local[:, 1], local[:, 0]))
    return bool(np.diff(np.r_[angles, angles[0] + 2 * np.pi]).max() <= np.pi)


def affine_rescue(left, right, original):
    """Preserve D links, and rescue only reciprocally unique, locally supported anchors."""
    out = {key: dict(arm) for key, arm in original.items()}
    pending = {key for key, arm in original.items() if arm["status"] == "ABSTAINED"}
    if not pending:
        return out

    def fail(reason, **details):
        for key in pending:
            out[key].update(rescue_reason=reason, **details)
        return out

    if (
        max(len(left), len(right)) > OPTIONS["maximum_detections"]
        or min(len(left), len(right)) <= OPTIONS["minimum_support"]
    ):
        return fail("INSUFFICIENT_OR_OVER_CAP_POPULATION")
    if any(arm.get("hypothesis_cap_reached") for arm in original.values()):
        return fail("ORIGINAL_SEARCH_CAP_UNRESOLVED")
    a_keys, b_keys = sorted(left), sorted(right)
    x, y = _points(left[k] for k in a_keys), _points(right[k] for k in b_keys)
    prior = next(
        (
            arm.get("similarity_scale_re_im_translation_xy")
            for arm in original.values()
            if arm["status"] == "PROPOSED"
        ),
        None,
    )
    seeds, capped = _seeds(x, y, prior)
    if capped:
        return fail("AFFINE_SEED_BUDGET_UNRESOLVED", rescue_hypotheses=len(seeds))
    models = {}
    for matrix, offset in seeds:
        initial = _links(x, y, matrix, offset, OPTIONS["initial_radius_px"])
        fit = _fit(x, y, initial)
        if fit is None:
            continue
        first = _links(x, y, *fit, OPTIONS["support_radius_px"])
        refined = _fit(x, y, first)
        if refined is None:
            continue
        matches = _links(x, y, *refined, OPTIONS["support_radius_px"])
        count = len(matches)
        if (
            count < OPTIONS["minimum_support"] + 1
            or count / max(len(x), len(y)) < OPTIONS["minimum_overlap"]
        ):
            continue
        residual = float(np.median([v[1] for v in matches.values()]))
        if residual > OPTIONS["model_residual_px"]:
            continue
        key = tuple((i, b) for i, (b, _) in matches.items())
        if key not in models or residual < models[key][0]:
            models[key] = (residual, matches, refined)
    if not models:
        return fail("NO_BOUNDED_AFFINE_SUPPORT", rescue_hypotheses=len(seeds))
    ranked = sorted(models.values(), key=lambda v: (-len(v[1]), v[0]))
    residual, best, fit = ranked[0]
    near = [
        model
        for model in ranked[1:]
        if len(model[1]) >= len(best) - OPTIONS["support_competition_delta"]
        and model[0] <= residual + OPTIONS["residual_competition_px"]
    ]
    reserved = {v["target"] for v in original.values() if v["status"] == "PROPOSED"}
    for i, key in enumerate(a_keys):
        if key not in pending:
            continue
        evidence = {
            "rescue_hypotheses": len(seeds),
            "rescue_support": len(best),
            "rescue_model_residual_px": residual,
        }
        out[key].update(evidence, rescue_reason="NO_UNIQUE_LOCAL_INLIER")
        if i not in best:
            continue
        j, _ = best[i]
        if b_keys[j] in reserved:
            out[key]["rescue_reason"] = "TARGET_RESERVED_BY_ORIGINAL"
            continue
        if any(model[1].get(i, (-1, None))[0] != j for model in near):
            out[key]["rescue_reason"] = "COMPETING_AFFINE_MODELS"
            continue
        # Refit without this anchor: it cannot establish the model used to rescue itself.
        other = {k: v for k, v in best.items() if k != i}
        independent = _fit(x, y, other)
        if independent is None or not _surrounded(x[i], x[list(other)]):
            continue
        corroborated = _links(x, y, *independent, OPTIONS["target_radius_px"])
        if corroborated.get(i, (-1, None))[0] != j:
            continue
        out[key] = advanced._result(
            "PROPOSED",
            "INDEPENDENT_LOCAL_AFFINE_RESCUE",
            b_keys[j],
            residual_px=corroborated[i][1],
            rescue_affine_matrix=independent[0].tolist(),
            rescue_offset_px=independent[1].tolist(),
            **evidence,
        )
    return out


def eligible_pairs(groups):
    """Return canonical adjacent-pair eligibility and pass-detection rosters."""
    frames, detections = {}, {}
    for group in groups:
        scope = group["well"], group["site_or_scope"]
        for frame in group["frames"]:
            if frame["status"] == "observed" and frame["registration_qc"] == "pass":
                key = (*scope, frame["day"])
                frames[key] = frame
                detections[key] = {
                    d["detection_id"]: advanced._point(d)
                    for d in frame["detections"]
                    if d["qc"] == "pass"
                }
    pairs = {
        (*key, b)
        for key in frames
        for a, b in pairwise(sparse.DAYS)
        if key[-1] == a
        and detections[key]
        and (dest := (*key[:2], b)) in frames
        and (detections[dest] or not frames[dest]["detections"])
    }
    return pairs, detections


def _graph(groups, rows, method):
    projected = [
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
    return legacy._graph(groups, projected)["B"]


def _admitted_legacy(document, admitted, frames, times):
    start = perf_counter()
    # The legacy comparator calculates a distance even for an excluded recorded
    # proposal. Project only admitted dispositions; do not mutate the locked packet.
    baseline = document["baseline"]
    view = {
        **document,
        "baseline": {
            **baseline,
            "links": [
                link
                for link in baseline["links"]
                if (link["well"], link["site_or_scope"], link["from_day"], link["to_day"])
                in admitted
                and link["from_detection"]
                in frames[(link["well"], link["site_or_scope"], link["from_day"])]
            ],
        },
    }
    base = sparse.compare(
        view, max_distance_px=legacy.DISTANCE_PX, ambiguity_margin_px=legacy.AMBIGUITY_PX
    )
    groups = base["input_groups"]
    rows = list(legacy._anchor_rows(base, groups))
    times["B_AND_C_SHARED"] += perf_counter() - start
    outputs, skip = {}, {}
    new_arms = {
        "C_PLUS_NO_TEMPORAL": advanced.neighborhood,
        "C_PLUS_NO_REGISTRATION": lambda p, q: advanced.neighborhood(p, q, registration=False),
        "D": advanced.constellation,
    }
    for row in rows:
        scope = row["well"], row["site_or_scope"]
        a, b = row["from_day"], row["to_day"]
        key = (*scope, a, b)
        if row["shared_qc"] and key not in admitted:
            raise ValueError("Comparator row outside admitted pairs")
        if row["shared_qc"] and key not in outputs:
            left, right = frames[(*scope, a)], frames[(*scope, b)]
            outputs[key] = {}
            for name, method in new_arms.items():
                start = perf_counter()
                outputs[key][name] = method(left, right)
                times[name] += perf_counter() - start
            i = sparse.DAYS.index(a)
            if i + 2 < len(sparse.DAYS):
                c = sparse.DAYS[i + 2]
                if (*scope, b, c) in admitted:
                    start = perf_counter()
                    direct = advanced.constellation(left, frames[(*scope, c)])
                    times["TEMPORAL_SKIP_CHECK"] += perf_counter() - start
                    skip.update({(*scope, a, node): value for node, value in direct.items()})
        for name in new_arms:
            row["arms"][name] = (
                outputs[key][name][row["from_detection"]]
                if row["shared_qc"]
                else advanced._result("BLOCKED", row["arms"]["B"]["reason"])
            )
    start = perf_counter()
    advanced.temporal_veto(rows, skip)
    advanced.temporal_veto(
        rows, skip, source="C_PLUS_NO_REGISTRATION", output="C_PLUS_NO_REGISTRATION"
    )
    times["TEMPORAL_VETO"] += perf_counter() - start
    start = perf_counter()
    for row in rows:
        row["arms"]["U"] = advanced.uncertainty(row)
        for name in advanced.METHODS[2:]:
            arm = row["arms"][name]
            arm["comparable"] = row["shared_qc"] and arm["status"] in legacy.DETERMINATE
        a = row["arms"]["A"]
        if not row["shared_qc"]:
            row["arms"]["A"] = {
                **advanced._result("BLOCKED", row["arms"]["B"]["reason"]),
                "comparable": False,
            }
        elif document["evidence_type"] == "AUTHENTIC_SOURCE_METADATA":
            a["reason"] = "EXACT_RECORDED_FROZEN_PRODUCTION_NOT_EXECUTED"
    times["UNCERTAINTY"] += perf_counter() - start
    return {
        "evidence_type": document["evidence_type"],
        "population_sha256": base["population_sha256"],
        "sources": base["sources"],
        "groups": groups,
        "visits": list(legacy._visit_rows(groups)),
        "links": rows,
        "graph": {m: _graph(groups, rows, m) for m in ("A", *advanced.METHODS)},
        "methods": ["A", *advanced.METHODS],
    }


def _add_rescue(prediction, frames, times):
    rows = prediction["links"]
    by_pair = defaultdict(list)
    for row in rows:
        key = row["well"], row["site_or_scope"], row["from_day"], row["to_day"]
        if row["shared_qc"]:
            by_pair[key].append(row)
        else:
            row["arms"][RESCUE] = dict(row["arms"]["D"])
    start = perf_counter()
    for (*scope, a, b), subset in by_pair.items():
        old = {row["from_detection"]: row["arms"]["D"] for row in subset}
        new = affine_rescue(frames[(*scope, a)], frames[(*scope, b)], old)
        for row in subset:
            arm = new[row["from_detection"]]
            arm["comparable"] = arm["status"] in legacy.DETERMINATE
            row["arms"][RESCUE] = arm
    times[RESCUE] += perf_counter() - start
    prediction["graph"][RESCUE] = _graph(prediction["groups"], rows, RESCUE)
    prediction["methods"].append(RESCUE)
    prediction["options"] = {"phase5": advanced.OPTIONS, "affine_rescue": OPTIONS}


def _evaluate(document, *, admitted=None, timings=None, experimental_affine=True):
    times = defaultdict(float)
    if admitted is None:
        prediction = advanced.evaluate(document, timings=times)
        _, frames = eligible_pairs(prediction["groups"])
    else:
        document = sparse.validate_bundle(document)
        eligible, frames = eligible_pairs(document["groups"])
        if eligible != admitted:
            raise ValueError("Geometry and admission pair sets differ")
        prediction = _admitted_legacy(document, admitted, frames, times)
    if experimental_affine:
        _add_rescue(prediction, frames, times)
    rows = prediction["links"]
    if admitted is not None:
        expected = {(w, site, a, b, k) for w, site, a, b in admitted for k in frames[(w, site, a)]}
        actual = [
            (r["well"], r["site_or_scope"], r["from_day"], r["to_day"], r["from_detection"])
            for r in rows
            if r["shared_qc"]
        ]
        if set(actual) != expected or len(actual) != len(expected):
            raise ValueError("Comparator anchor roster mismatch")
        for row in rows:
            if set(row["arms"]) != set(prediction["methods"]):
                raise ValueError("Comparator method roster mismatch")
            if row["shared_qc"]:
                targets = frames[(row["well"], row["site_or_scope"], row["to_day"])]
                if row["arms"]["A"]["status"] not in ("PROPOSED", "NO_CANDIDATE", "ABSTAINED"):
                    raise ValueError("Admitted row missing recorded disposition")
                for arm in row["arms"].values():
                    if arm["status"] == "PROPOSED" and arm["target"] not in targets:
                        raise ValueError("Comparator target outside admitted roster")
    if timings is not None:
        timings.update(times)
    return prediction


def evaluate(document, *, timings=None):
    """Public synthetic entry point; authentic input must go through the adapter."""
    return _evaluate(document, timings=timings)


def disposition_summary(rows, methods):
    """Per-arm counts and agreement on determinate same-roster decisions."""
    eligible = [row["arms"] for row in rows if row["shared_qc"]]
    totals = {}
    for method in methods:
        arms = [a[method] for a in eligible]
        counts = Counter(a["status"] for a in arms)
        totals[method] = {
            "eligible_anchors": len(eligible),
            "status_counts": dict(sorted(counts.items())),
            "coverage": counts["PROPOSED"] / len(eligible) if eligible else None,
            "uncertainty": dict(
                sorted(Counter(a.get("uncertainty", "NOT_SCORED") for a in arms).items())
            ),
        }
    comparisons = {}
    for a, b in pairwise_methods(methods):
        states = Counter((arms[a]["status"], arms[b]["status"]) for arms in eligible)
        comparable = [
            (arms[a], arms[b])
            for arms in eligible
            if arms[a]["comparable"] and arms[b]["comparable"]
        ]
        same = sum((p["status"], p["target"]) == (q["status"], q["target"]) for p, q in comparable)
        comparisons[f"{a}_vs_{b}"] = {
            "comparable": len(comparable),
            "same": same,
            "different": len(comparable) - same,
            "status_pairs": {f"{p}/{q}": n for (p, q), n in sorted(states.items())},
        }
    return totals, comparisons


def pairwise_methods(methods):
    """All unordered pairs in fixed method order."""
    return ((a, b) for i, a in enumerate(methods) for b in methods[i + 1 :])
