"""Synthetic-only, non-adopted comparison and graph over sparse 488 receipts."""

import copy
import hashlib
import json
import math
import os
import re
from collections import Counter, defaultdict
from html import escape
from itertools import pairwise
from pathlib import Path

from . import sparse_tracking_benchmark as sparse
from .full_plate import REPO, plain, private_output

DAYS = sparse.DAYS
METHODS = ("A", "B", "C")
DETERMINATE = {"PROPOSED", "NO_CANDIDATE"}
DISTANCE_PX = 60.0
AMBIGUITY_PX = 10.0
NEIGHBORS = 4
MIN_SUPPORT = 2
RESIDUAL_PX = 5.0
RESIDUAL_MARGIN_PX = 2.0
C_MAX_PER_FRAME = 128
C_MAX_PAIR_CELLS = 12_000
ALTERNATIVE_LIMIT = 4
EPS = 1e-9
LIMITS = (
    "Synthetic software diagnostics only. No authentic image or production tracker was run.",
    "Declared source and transform lineage is not physical FOV or biological verification.",
    "Proposals and fragments are hypotheses, not independently accepted identities or ROI ownership.",
    "Missing observations do not establish loss; a later visit does not establish reappearance.",
    "No accuracy, precision, recall, identity switches, or biological loss is scored.",
)


def _distance(left, right):
    return math.hypot(left["x_px"] - right["x_px"], left["y_px"] - right["y_px"])


def _near(a, b):
    return math.isclose(a, b, rel_tol=0, abs_tol=EPS)


def _descriptors(detections):
    descriptors = {}
    for anchor in detections:
        candidates = []
        for other in detections:
            dx = other["x_px"] - anchor["x_px"]
            dy = other["y_px"] - anchor["y_px"]
            distance = math.hypot(dx, dy)
            if 0 < distance <= DISTANCE_PX:
                candidates.append((distance, dx, dy))
        candidates.sort()
        if len(candidates) > NEIGHBORS and _near(
            candidates[NEIGHBORS - 1][0], candidates[NEIGHBORS][0]
        ):
            descriptors[anchor["detection_id"]] = None
        else:
            descriptors[anchor["detection_id"]] = [(dx, dy) for _, dx, dy in candidates[:NEIGHBORS]]
    return descriptors


def _unique_minima(matrix):
    """Indices of sole nearest values, with a fixed floating-point tie tolerance."""
    out = []
    for values in matrix:
        ranked = sorted(enumerate(values), key=lambda item: item[1])
        if ranked and (len(ranked) == 1 or not _near(ranked[0][1], ranked[1][1])):
            out.append(ranked[0][0])
        else:
            out.append(None)
    return out


def _support(left, right):
    if left is None or right is None:
        return 0, None, "NEIGHBOR_CUTOFF_TIE"
    if len(left) < MIN_SUPPORT or len(right) < MIN_SUPPORT:
        return 0, None, "INSUFFICIENT_NEIGHBORS"
    distances = [[math.hypot(x - u, y - v) for u, v in right] for x, y in left]
    forward = _unique_minima(distances)
    reverse = _unique_minima(zip(*distances))
    residuals = [
        distances[i][j]
        for i, j in enumerate(forward)
        if j is not None and reverse[j] == i and distances[i][j] <= RESIDUAL_PX
    ]
    count = len(residuals)
    return (
        count,
        math.fsum(residuals) / count if count else None,
        "SUPPORTED" if count >= MIN_SUPPORT else "INSUFFICIENT_RECIPROCAL_VECTORS",
    )


def _rank(alternative):
    residual = alternative["mean_residual_px"]
    return -alternative["support"], math.inf if residual is None else residual


def _clear_best(ranked):
    if not ranked:
        return None
    first = ranked[0]
    if len(ranked) > 1:
        second = ranked[1]
        if (
            first["support"] == second["support"]
            and second["mean_residual_px"] - first["mean_residual_px"] <= RESIDUAL_MARGIN_PX + EPS
        ):
            return None
    return first


def _outcome(status, reason, target=None, **evidence):
    return {"status": status, "reason": reason, "target": target, **evidence}


def _arm_c(rows, left, right, descriptors, scope, day, next_day):
    active = {row["from_detection"] for row in rows if row["status"] != "BLOCKED"}
    left = [d for d in left if d["detection_id"] in active]
    right = [d for d in right if d["qc"] == "pass"]
    out = {
        row["from_detection"]: _outcome(
            "BLOCKED", row["reason"], candidate_count=None, alternatives=[]
        )
        for row in rows
        if row["status"] == "BLOCKED"
    }
    if not left:
        return out
    if not right:
        out.update(
            (
                d["detection_id"],
                _outcome(
                    "NO_CANDIDATE",
                    "NO_ELIGIBLE_DESTINATION_WITHIN_GATE",
                    candidate_count=0,
                    alternatives=[],
                ),
            )
            for d in left
        )
        return out
    if max(len(left), len(right)) > C_MAX_PER_FRAME or len(left) * len(right) > C_MAX_PAIR_CELLS:
        out.update(
            (
                d["detection_id"],
                _outcome(
                    "NOT_EVALUATED", "C_PAIR_COMPUTE_BUDGET", candidate_count=None, alternatives=[]
                ),
            )
            for d in left
        )
        return out
    left_key, right_key = (*scope, day), (*scope, next_day)
    if left_key not in descriptors:
        descriptors[left_key] = _descriptors(left)
    if right_key not in descriptors:
        descriptors[right_key] = _descriptors(right)
    left_desc, right_desc = descriptors[left_key], descriptors[right_key]
    all_candidates, reverse = defaultdict(list), defaultdict(list)
    for src in left:
        sid = src["detection_id"]
        for dst in right:
            distance = _distance(src, dst)
            if distance > DISTANCE_PX:
                continue
            tid = dst["detection_id"]
            count, residual, reason = _support(left_desc[sid], right_desc[tid])
            alt = {
                "source": sid,
                "target": tid,
                "distance_px": distance,
                "support": count,
                "mean_residual_px": residual,
                "reason": reason,
            }
            all_candidates[sid].append(alt)
            if count >= MIN_SUPPORT:
                reverse[tid].append(alt)
    for ranking in reverse.values():
        ranking.sort(key=lambda alt: (*_rank(alt), alt["source"]))
    for sid in sorted(active):
        ranked = sorted(all_candidates[sid], key=lambda alt: (*_rank(alt), alt["target"]))
        qualified = [alt for alt in ranked if alt["support"] >= MIN_SUPPORT]
        evidence = {"candidate_count": len(ranked), "alternatives": ranked[:ALTERNATIVE_LIMIT]}
        best = _clear_best(qualified)
        if not ranked:
            decision = _outcome("NO_CANDIDATE", "NO_ELIGIBLE_DESTINATION_WITHIN_GATE", **evidence)
        elif not qualified:
            decision = _outcome("ABSTAINED", "INSUFFICIENT_NEIGHBORHOOD_SUPPORT", **evidence)
        elif not best:
            decision = _outcome("ABSTAINED", "AMBIGUOUS_NEIGHBORHOOD_DESTINATION", **evidence)
        elif _clear_best(reverse[best["target"]]) != best:
            decision = _outcome("ABSTAINED", "REVERSE_NEIGHBORHOOD_COMPETITION", **evidence)
        else:
            decision = _outcome(
                "PROPOSED", "RECIPROCAL_488_NEIGHBORHOOD_NOT_IDENTITY", best["target"], **evidence
            )
        out[sid] = decision
    return out


def _visit_rows(groups):
    for group in groups:
        frames = {frame["day"]: frame for frame in group["frames"]}
        for day in DAYS:
            frame = frames.get(day)
            detections = frame["detections"] if frame else []
            status = frame["status"] if frame else "unrecorded"
            registration = frame["registration_qc"] if frame else "unrecorded"
            if status != "observed":
                disposition = status.upper()
            elif registration != "pass":
                disposition = "REGISTRATION_QC_BLOCKED"
            elif not detections:
                disposition = "OBSERVED_EMPTY"
            elif not any(d["qc"] == "pass" for d in detections):
                disposition = "DETECTION_QC_BLOCKED"
            else:
                disposition = "OBSERVED_WITH_ELIGIBLE_DETECTIONS"
            yield {
                **{k: group[k] for k in ("well", "site_or_scope", "case_id", "difficulty")},
                "day": day,
                "visit_status": status,
                "registration_qc": registration,
                "disposition": disposition,
                "registered_source_id": frame.get("registered_source_id") if frame else None,
                "detection_count": len(detections),
                "passing_detections": sum(d["qc"] == "pass" for d in detections),
            }


def _anchor_rows(b, groups):
    per_pair = defaultdict(list)
    for row in b["links"]:
        per_pair[(row["well"], row["site_or_scope"], row["from_day"])].append(row)
    for group in groups:
        scope = group["well"], group["site_or_scope"]
        frames = {frame["day"]: frame for frame in group["frames"]}
        descriptors = {}
        for day, next_day in pairwise(DAYS):
            key = (*scope, day)
            rows = per_pair.get(key, [])
            if not rows:
                continue
            future = frames.get(next_day, {}).get("detections", [])
            passing = {d["detection_id"] for d in future if d["qc"] == "pass"}
            c = _arm_c(rows, frames[day]["detections"], future, descriptors, scope, day, next_day)
            for row in rows:
                sid = row["from_detection"]
                a_status = row["baseline_status"]
                arms = {
                    "A": _outcome(
                        a_status,
                        "NO_EXACT_RECORDED_BASELINE"
                        if a_status == "UNAVAILABLE"
                        else "RECORDED_NON_PRODUCTION_FIXTURE_CONTROL",
                        row["baseline_to_detection"],
                        flags=row["baseline_flags"],
                    ),
                    "B": _outcome(
                        row["status"],
                        row["reason"],
                        row["proposed_to_detection"],
                        nearest=row["nearest_to_detection"],
                        distance_px=row["distance_px"],
                        runner_up_gap_px=row["runner_up_gap_px"],
                        destination_ambiguous=row["destination_ambiguous"],
                        many_to_one_competition=row["many_to_one_competition"],
                    ),
                    "C": c[sid],
                }
                shared_qc = row["status"] != "BLOCKED"
                for outcome in arms.values():
                    outcome["comparable"] = (
                        shared_qc
                        and outcome["status"] in DETERMINATE
                        and (outcome["status"] != "PROPOSED" or outcome["target"] in passing)
                    )
                yield {
                    **{
                        k: row[k]
                        for k in (
                            "well",
                            "site_or_scope",
                            "case_id",
                            "difficulty",
                            "from_day",
                            "to_day",
                            "from_detection",
                            "from_neuron_candidate",
                            "coordinate_frame",
                        )
                    },
                    "shared_qc": shared_qc,
                    "arms": arms,
                }


def _graph(groups, rows):
    nodes = {
        (g["well"], g["site_or_scope"], f["day"], d["detection_id"])
        for g in groups
        for f in g["frames"]
        for d in f["detections"]
        if f["registration_qc"] == "pass" and d["qc"] == "pass"
    }
    graphs = {}
    for method in METHODS:
        proposals = []
        incoming = Counter()
        for row in rows:
            outcome = row["arms"][method]
            if outcome["status"] != "PROPOSED":
                outcome["graph_status"] = "NO_PROPOSED_EDGE"
                continue
            scope = row["well"], row["site_or_scope"]
            src = (*scope, row["from_day"], row["from_detection"])
            dst = (*scope, row["to_day"], outcome["target"])
            if not outcome["comparable"] or src not in nodes or dst not in nodes:
                outcome["graph_status"] = "UNRESOLVED_QC"
                continue
            proposals.append((src, dst, outcome))
            incoming[dst] += 1
        edges = {}
        for src, dst, outcome in proposals:
            if incoming[dst] == 1:
                edges[src] = dst
                outcome["graph_status"] = "HYPOTHESIS_EDGE"
            else:
                outcome["graph_status"] = "UNRESOLVED_TARGET_COLLISION"
        fragments = []
        active_nodes = (
            nodes
            if method != "A"
            else {
                (row["well"], row["site_or_scope"], row["from_day"], row["from_detection"])
                for row in rows
                if row["arms"][method]["comparable"]
            }
            | set(edges.values())
        )
        for start in sorted(active_nodes - set(edges.values())):
            fragment = [start]
            while fragment[-1] in edges:
                fragment.append(edges[fragment[-1]])
            fragments.append(fragment)
        graphs[method] = {
            "graph_status": (
                "UNAVAILABLE"
                if method == "A"
                and not any(row["arms"][method]["status"] != "UNAVAILABLE" for row in rows)
                else "HYPOTHESES_NOT_CONFIRMED"
            ),
            "nodes_with_eligible_observation": len(nodes),
            "proposed_edges": sum(row["arms"][method]["status"] == "PROPOSED" for row in rows),
            "hypothesis_edges": len(edges),
            "collision_targets": sum(n > 1 for n in incoming.values()),
            "collision_edges": sum(n for n in incoming.values() if n > 1),
            "fragments": [[list(node) for node in fragment] for fragment in fragments],
            "fragment_length_histogram": dict(
                sorted(Counter(str(len(fragment)) for fragment in fragments).items())
            ),
            "full_nine_visit_hypotheses": sum(len(fragment) == len(DAYS) for fragment in fragments),
            "accepted_independent_links": None,
            "biological_reappearance": None,
        }
    return graphs


def _summary(rows):
    comparisons = {}
    for first, second in (("A", "B"), ("A", "C"), ("B", "C")):
        values = []
        for row in rows:
            a, b = row["arms"][first], row["arms"][second]
            if a["comparable"] and b["comparable"]:
                values.append((a["status"], a["target"]) == (b["status"], b["target"]))
        comparisons[f"{first}_vs_{second}"] = {
            "denominator": len(values),
            "agreements": sum(values) if values else None,
            "disagreements": len(values) - sum(values) if values else None,
        }
    return {
        "anchor_rows": len(rows),
        "shared_qc_anchor_rows": sum(row["shared_qc"] for row in rows),
        "method_status_counts": {
            method: dict(sorted(Counter(row["arms"][method]["status"] for row in rows).items()))
            for method in METHODS
        },
        "agreement_not_accuracy": comparisons,
    }


def evaluate(document):
    """Normalize v1 input once through B and add C/graph; never accept authentic receipts."""
    if not isinstance(document, dict) or document.get("evidence_type") != "SOFTWARE_FIXTURE_ONLY":
        raise ValueError("Authentic execution blocked: require SOFTWARE_FIXTURE_ONLY")
    b = sparse.compare(document, max_distance_px=DISTANCE_PX, ambiguity_margin_px=AMBIGUITY_PX)
    groups = b["input_groups"]
    visits = list(_visit_rows(groups))
    rows = list(_anchor_rows(b, groups))
    graph = _graph(groups, rows)
    by_group, by_difficulty = defaultdict(list), defaultdict(list)
    for row in rows:
        by_group[row["well"], row["site_or_scope"]].append(row)
        by_difficulty[row["difficulty"]].append(row)
    return {
        "schema_version": "tmem.longitudinal_diagnostics.v1",
        "evidence_type": b["evidence_type"],
        "authentic_comparison": "BLOCKED",
        "scientific_inference_ready": False,
        "adopted": False,
        "precision": None,
        "recall": None,
        "tracking_accuracy": None,
        "identity_switches": None,
        "biological_loss": None,
        "expected_days": list(DAYS),
        "population_sha256": b["population_sha256"],
        "provenance": b["provenance"],
        "selection": b["selection"],
        "source_assurance": b["source_assurance"],
        "sources": b["sources"],
        "input_groups": groups,
        "visits": visits,
        "pair_coverage": b["pair_coverage"],
        "links": rows,
        "graph": graph,
        "methods": {
            "A": {
                "availability": b["baseline_availability"],
                "production_executed_here": False,
                "recorded_fixture_context": {
                    k: v for k, v in b["baseline_declaration"].items() if k != "links"
                }
                if b["baseline_declaration"]
                else None,
            },
            "B": {"method": "UNCHANGED_SPARSE_DISTANCE_AND_AMBIGUITY", **b["options"]},
            "C": {
                "method": "RELATIVE_XY_RECIPROCAL_NEIGHBORHOOD_V1",
                "channel": "488",
                "max_distance_px": DISTANCE_PX,
                "neighbors": NEIGHBORS,
                "min_support": MIN_SUPPORT,
                "max_vector_residual_px": RESIDUAL_PX,
                "min_tied_support_residual_margin_px_exclusive": RESIDUAL_MARGIN_PX,
                "max_detections_per_frame": C_MAX_PER_FRAME,
                "max_pair_cells": C_MAX_PAIR_CELLS,
                "max_reported_alternatives": ALTERNATIVE_LIMIT,
                "tie_epsilon": EPS,
                "bridge_missing_visits": False,
                "use_scores": False,
            },
        },
        "counts": {
            "wells": len({g["well"] for g in groups}),
            "groups": len(groups),
            "scheduled_visits": len(visits),
            "scheduled_pairs": len(b["pair_coverage"]),
            "eligible_visit_pairs": b["counts"]["eligible_visit_pairs"],
            "detections": b["counts"]["detections"],
            "visit_disposition": dict(sorted(Counter(v["disposition"] for v in visits).items())),
            **_summary(rows),
        },
        "by_group": [
            {
                **{k: g[k] for k in ("well", "site_or_scope", "case_id", "difficulty")},
                **_summary(by_group[g["well"], g["site_or_scope"]]),
            }
            for g in groups
        ],
        "by_difficulty": {
            difficulty: _summary(by_difficulty[difficulty])
            for difficulty in sorted({g["difficulty"] for g in groups})
        },
        "limits": list(LIMITS),
    }


def _html(report):
    def table(headers, rows):
        def cells(tag, row):
            return "".join(f"<{tag}>{escape(str(value))}</{tag}>" for value in row)

        body = "".join(f"<tr>{cells('td', row)}</tr>" for row in rows)
        return f"<table><thead><tr>{cells('th', headers)}</tr></thead><tbody>{body}</tbody></table>"

    counts = report["counts"]
    agreements = counts["agreement_not_accuracy"]
    statuses = counts["method_status_counts"]
    methods = table(
        ("Arm", "Disposition counts", "Hypothesis edges", "Full-nine hypotheses"),
        [
            (
                key,
                json.dumps(statuses[key], sort_keys=True),
                report["graph"][key]["hypothesis_edges"],
                report["graph"][key]["full_nine_visit_hypotheses"],
            )
            for key in METHODS
        ],
    )
    compares = table(
        ("Pair", "Comparable denominator", "Agreements", "Disagreements"),
        [
            (key, v["denominator"], v["agreements"], v["disagreements"])
            for key, v in agreements.items()
        ],
    )
    by_group = table(
        ("Well", "Site/scope", "Difficulty", "Anchor rows", "Shared QC", "A", "B", "C"),
        [
            (
                g["well"],
                g["site_or_scope"],
                g["difficulty"],
                g["anchor_rows"],
                g["shared_qc_anchor_rows"],
                *(json.dumps(g["method_status_counts"][key], sort_keys=True) for key in METHODS),
            )
            for g in report["by_group"]
        ],
    )
    visits = table(
        ("Well", "Site/scope", "Day", "Disposition", "Registration QC", "Detections"),
        [
            (
                v["well"],
                v["site_or_scope"],
                v["day"],
                v["disposition"],
                v["registration_qc"],
                v["detection_count"],
            )
            for v in report["visits"]
        ],
    )
    limits = "".join(f"<li>{escape(limit)}</li>" for limit in LIMITS)
    return (
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Longitudinal 488 software diagnostics</title>"
        "<style>body{font:16px system-ui;max-width:90rem;margin:2rem auto;padding:0 1rem}"
        "table{border-collapse:collapse;width:100%;margin-bottom:2rem}th,td{padding:.35rem;"
        "border-bottom:1px solid #aaa;text-align:left;overflow-wrap:anywhere}</style>"
        "<h1>Longitudinal 488 software diagnostics</h1>"
        f"<p>Synthetic only; authentic evaluation blocked. A: "
        f"{escape(report['methods']['A']['availability'])}. "
        f"{counts['groups']} scopes, {counts['scheduled_visits']} scheduled visits, "
        f"{counts['scheduled_pairs']} adjacent pairs.</p><ul>{limits}</ul>"
        f"<h2>Methods</h2>{methods}<h2>Agreement, not accuracy</h2>{compares}"
        f"<h2>Scope outcomes</h2>{by_group}<h2>Visit coverage</h2>{visits}</html>\n"
    )


def _association_rows(report):
    for row in report["links"]:
        flat = {k: v for k, v in row.items() if k != "arms"}
        for method, outcome in row["arms"].items():
            for field in ("status", "reason", "target", "comparable", "graph_status"):
                flat[f"{method.lower()}_{field}"] = outcome[field]
        yield flat


def run(input_path, output_dir, *, expected_sha256):
    """Run locked metadata only; validate fully before allocating a private output."""
    if not isinstance(expected_sha256, str) or not re.fullmatch("[0-9a-f]{64}", expected_sha256):
        raise ValueError("Require a lowercase expected input SHA-256")
    document, digest = sparse._read(input_path)
    if digest != expected_sha256:
        raise ValueError("Input SHA-256 mismatch")
    report = evaluate(document)
    report.update(
        input_sha256=digest,
        frozen_source_snapshot=sparse.baseline_snapshot(),
        implementation_sha256={
            "longitudinal_diagnostics": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "sparse_tracking_benchmark": hashlib.sha256(
                Path(sparse.__file__).read_bytes()
            ).hexdigest(),
        },
    )
    output = private_output(output_dir, inputs=(input_path,))
    visits = report["visits"]
    fields = (
        "well",
        "site_or_scope",
        "case_id",
        "difficulty",
        "from_day",
        "to_day",
        "from_detection",
        "from_neuron_candidate",
        "coordinate_frame",
        "shared_qc",
        *(
            f"{method.lower()}_{field}"
            for method in METHODS
            for field in ("status", "reason", "target", "comparable", "graph_status")
        ),
    )
    sparse._csv(output / "visit_coverage.csv", visits, tuple(visits[0]))
    sparse._csv(output / "association_outcomes.csv", _association_rows(report), fields)
    sparse._text(output / "summary.html", _html(report))
    # Manifest last: its presence is the complete-output marker for resumable consumers.
    manifest_path = output / "longitudinal_manifest.json"
    with os.fdopen(
        os.open(manifest_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8"
    ) as stream:
        json.dump(report, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
    return report


def fixture_document():
    """Extend the existing synthetic v1 cases with stable asymmetric neighborhoods."""
    doc = sparse.fixture_document()
    by_case = {g["case_id"]: g for g in doc["groups"]}
    by_case["crowded"]["well"] = by_case["ordinary"]["well"]
    failed = by_case["failed-missing"]
    next(f for f in failed["frames"] if f["day"] == 20)["registration_qc"] = "unclear"
    template = copy.deepcopy(by_case["ordinary"])
    template.update(
        case_id="neighborhood",
        difficulty="stable-neighborhood",
        well="E05",
        site_or_scope="fixture:neighborhood",
        coordinate_frame="fixture-registered:neighborhood",
    )
    originals = {source["id"]: source for source in doc["sources"]}
    coords = ((72, 82), (89, 81), (101, 100), (76, 117), (104, 128))
    for index, frame in enumerate(template["frames"]):
        for role in ("original", "registered"):
            key = f"{role}_source_id"
            source = dict(originals[frame[key]])
            source["id"] = f"fixture:neighborhood:{frame['day']}:{role}"
            source["sha256"] = hashlib.sha256(source["id"].encode()).hexdigest()
            source["frame_id"] = (
                template["coordinate_frame"]
                if role == "registered"
                else f"fixture-detector:neighborhood:{frame['day']}"
            )
            doc["sources"].append(source)
            frame[key] = source["id"]
            frame[f"{role}_frame_id"] = source["frame_id"]
        frame["transform"].update(
            source_frame=frame["original_frame_id"],
            destination_frame=frame["registered_frame_id"],
            source_image_ids=[frame["original_source_id"]],
            destination_image_ids=[frame["registered_source_id"]],
        )
        prototype = frame["detections"][0]
        frame["detections"] = [
            dict(
                prototype,
                detection_id=f"d{index}-{j}",
                neuron_candidate_id=f"candidate-{j}",
                source_id=frame["registered_source_id"],
                frame_id=frame["registered_frame_id"],
                x_px=x + 2 * index,
                y_px=y + index,
            )
            for j, (x, y) in enumerate(coords)
        ]
    doc["groups"].append(template)
    doc["selection"]["case_ids"].append("neighborhood")
    doc["provenance"].update(
        run_id="longitudinal-software-fixture-v1",
        config_id="longitudinal-software-fixture-v1",
        config_sha256=hashlib.sha256(b"longitudinal software fixture v1").hexdigest(),
    )
    return sparse.validate_bundle(doc)


def make_fixture(path):
    path = plain(path)
    if (
        path.suffix != ".json"
        or path.exists()
        or not path.parent.is_dir()
        or path.is_relative_to(REPO)
        or REPO.is_relative_to(path)
    ):
        raise ValueError("Require a new .json fixture outside repository in an existing directory")
    fixture = fixture_document()
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8"
    ) as stream:
        json.dump(fixture, stream, indent=2, allow_nan=False)
        stream.write("\n")
    return path
