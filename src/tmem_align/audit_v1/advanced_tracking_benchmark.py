"""Deterministic independent synthetic truth, held-out scoring and private receipts."""

import copy
import hashlib
import json
import math
import os
import random
import resource
import sys
from collections import defaultdict
from itertools import pairwise
from pathlib import Path
from time import perf_counter

from . import advanced_tracking as advanced
from . import longitudinal_diagnostics as legacy
from . import sparse_tracking_benchmark as sparse
from .cohort_admission import _read_locked
from .full_plate import private_output

TRUTH_SCHEMA = "tmem.synthetic_neuron_truth.v1"
SEEDS = {"development": 20261108, "heldout": 918233}
CASES = (
    "ordinary",
    "large_shift",
    "rotation",
    "affine",
    "partial_overlap",
    "crowded",
    "jitter_dropout",
    "missing_return",
    "registration_failure",
    "identity_crossing",
)
DAYS = sparse.DAYS
COUNTS = (
    "eligible_anchors",
    "true_opportunities",
    "proposed",
    "correct",
    "incorrect",
    "missed",
    "abstained",
    "no_candidate",
    "blocked",
    "not_evaluated",
    "graph_edges",
    "graph_collisions",
    "identity_switches",
    "gap_return_opportunities",
    "gap_return_links",
    "truth_trajectories",
    "unavoidable_breaks",
    "added_breaks",
    "correct_fragments",
    "eligible_complete_tracks",
    "correct_complete_tracks",
    "uncertainty_low",
    "uncertainty_moderate",
    "uncertainty_high",
)
RATES = ("precision", "recall", "coverage", "abstention_rate", "complete_track_recall")


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _source_record(sid, fid):
    return {
        "id": sid,
        "sha256": hashlib.sha256(sid.encode()).hexdigest(),
        "channel": "488",
        "frame_id": fid,
        "shape_yx": [512, 512],
        "receipt_id": "synthetic identifier hash only",
    }


def _positions(rng, case):
    n = 18 if case == "crowded" else 10 if case == "partial_overlap" else 13
    span = 48 if case == "crowded" else 112
    pts = []
    for _ in range(n):
        for _ in range(300):
            p = complex(rng.uniform(-span, span), rng.uniform(-span, span))
            if all(abs(p - q) >= (4 if case == "crowded" else 11) for q in pts):
                break
        else:
            raise RuntimeError("Synthetic placement cap")
        pts.append(p)
    if case == "identity_crossing":
        pts[:2] = [complex(-13, 0), complex(13, 0)]
    return pts


def generate(split):
    """Generate independent fixed fixtures and separate opaque identity truth."""
    if split not in SEEDS:
        raise ValueError("Unknown synthetic split")
    seed = SEEDS[split]
    rng = random.Random(seed)
    document = sparse.fixture_document()
    document["sources"] = []
    document["groups"] = []
    document["selection"] = {
        "case_ids": list(CASES),
        "limits": "Invented 488 centroids; truth and simulation details held separately",
    }
    document["provenance"].update(
        run_id=f"advanced-synthetic-{split}-v1",
        config_id="advanced-synthetic-v1",
        config_sha256=_digest({"cases": CASES, "generator": 1, "seed": seed}),
    )
    truth_rows = []
    scenarios = []
    for ix, case in enumerate(CASES):
        local_seed = rng.getrandbits(63)
        local = random.Random(local_seed)
        opaque = random.Random(local_seed ^ 0x993482)
        identity_ids = random.Random(local_seed ^ 0x851924)
        well = f"{'B' if split == 'development' else 'F'}{1 + max(0, ix - 1):02}"
        site = f"fixture:{split}:{ix + 1}"
        common = f"fixture:registered:{split}:{ix}"
        points = _positions(local, case)
        identities = [f"latent:{identity_ids.getrandbits(96):024x}" for _ in points]
        group = {
            "well": well,
            "site_or_scope": site,
            "site_kind": "fixture",
            "case_id": case,
            "difficulty": case,
            "coordinate_frame": common,
            "units": "pixels",
            "shape_yx": [512, 512],
            "frames": [],
        }
        missing = 0
        for i, day in enumerate(DAYS):
            frame = {
                "day": day,
                "time_index": i,
                "status": "observed",
                "registration_qc": "pass",
                "flags": [],
                "detections": [],
            }
            if case == "missing_return" and i in (3, 4):
                missing += 1
                if i == 4:
                    continue
                frame.update(status="missing", registration_qc="missing")
                group["frames"].append(frame)
                continue
            if case == "registration_failure" and i in (2, 5):
                frame["registration_qc"] = "fail" if i == 2 else "unclear"
            original_frame = f"fixture:detector:{split}:{ix}:{day}"
            a, b = f"{site}:{day}:original", f"{site}:{day}:registered"
            document["sources"].extend(
                (_source_record(a, original_frame), _source_record(b, common))
            )
            frame.update(
                original_source_id=a,
                original_frame_id=original_frame,
                registered_source_id=b,
                registered_frame_id=common,
                transform={
                    "schema_version": "tmem.spatial_transform.v1",
                    "source_frame": original_frame,
                    "destination_frame": common,
                    "source_image_ids": [a],
                    "destination_image_ids": [b],
                    "source_shape_yx": [512, 512],
                    "destination_shape_yx": [512, 512],
                    "convention": "COLUMN_HOMOGENEOUS_XY",
                    "units": "pixels",
                    "matrix": copy.deepcopy(sparse.IDENTITY),
                    "evidence": "fixture declaration only",
                    "assurance": "AUTHENTICATED_SOFTWARE_FIXTURE_ONLY",
                },
            )
            scale = complex(math.cos(i * 0.21), math.sin(i * 0.21)) if case == "rotation" else 1
            translation = (
                complex(39 * (i % 2), 19 * (i % 2)) if case == "large_shift" else complex(2 * i, -i)
            )
            hits = []
            for j, p in enumerate(points):
                if case == "partial_overlap" and ((j + i) % 6 in (0, 1) or (i % 2 and j == 2)):
                    continue
                if case == "jitter_dropout" and local.random() < 0.19:
                    continue
                if case == "identity_crossing" and j < 2:
                    p = complex(
                        (-1 if j == 0 else 1) * (13 - 3.25 * i), (-1 if j == 0 else 1) * 1.5
                    )
                if case == "affine":
                    p = complex(
                        (1 + 0.06 * i) * p.real + 0.14 * i * p.imag, (1 - 0.035 * i) * p.imag
                    )
                jitter = 3.5 if case == "jitter_dropout" else 0.32
                z = (
                    245
                    + 245j
                    + scale * p
                    + translation
                    + complex(local.gauss(0, jitter), local.gauss(0, jitter))
                )
                quality = "fail" if case == "jitter_dropout" and local.random() < 0.12 else "pass"
                hits.append((z, identities[j], quality))
            if case in {"crowded", "partial_overlap", "identity_crossing"} and i % 2:
                hits.append(
                    (complex(local.uniform(215, 280), local.uniform(215, 280)), None, "pass")
                )
            opaque.shuffle(hits)
            for z, identity, quality in hits:
                identifier = f"d:{opaque.getrandbits(96):024x}"
                owner = f"candidate:{opaque.getrandbits(96):024x}"
                frame["detections"].append(
                    {
                        "detection_id": identifier,
                        "neuron_candidate_id": owner,
                        "source_id": b,
                        "frame_id": common,
                        "x_px": round(z.real, 6),
                        "y_px": round(z.imag, 6),
                        "channel": "488",
                        "qc": quality,
                        "flags": [],
                    }
                )
                truth_rows.append(
                    {
                        "well": well,
                        "site_or_scope": site,
                        "day": day,
                        "detection_id": identifier,
                        "identity": identity,
                    }
                )
            group["frames"].append(frame)
        document["groups"].append(group)
        scenarios.append(
            {
                "well": well,
                "site_or_scope": site,
                "difficulty": case,
                "seed": local_seed,
                "latent_count": len(points),
                "missing_visit_count": missing,
                "appearance": "localization and detection-QC proxy only",
            }
        )
    document = sparse.validate_bundle(document)
    return document, {
        "schema_version": TRUTH_SCHEMA,
        "split": split,
        "seed": seed,
        "generator_version": 1,
        "population_sha256": sparse.population_digest(document),
        "scenarios": sorted(scenarios, key=lambda r: (r["well"], r["site_or_scope"])),
        "labels": sorted(truth_rows, key=_key),
    }


def _key(row):
    return row["well"], row["site_or_scope"], row["day"], row["detection_id"]


def validate_truth(document, truth):
    """Check exact roster, population, split and per-visit identity uniqueness."""
    if not isinstance(document, dict) or document.get("evidence_type") != "SOFTWARE_FIXTURE_ONLY":
        raise ValueError("Authentic execution blocked")
    keys = {
        "schema_version",
        "split",
        "seed",
        "generator_version",
        "population_sha256",
        "scenarios",
        "labels",
    }
    if (
        not isinstance(truth, dict)
        or set(truth) != keys
        or truth["schema_version"] != TRUTH_SCHEMA
        or not isinstance(truth["split"], str)
        or truth["split"] not in SEEDS
        or type(truth["seed"]) is not int
        or truth["seed"] != SEEDS[truth["split"]]
        or type(truth["generator_version"]) is not int
        or truth["generator_version"] != 1
    ):
        raise ValueError("Foreign synthetic truth or split")
    document = sparse.validate_bundle(document)
    if truth["population_sha256"] != sparse.population_digest(document):
        raise ValueError("Synthetic truth population mismatch")
    scopes = {(g["well"], g["site_or_scope"]): g for g in document["groups"]}
    if document["provenance"]["run_id"] != f"advanced-synthetic-{truth['split']}-v1":
        raise ValueError("Synthetic split does not match receipt")
    scenarios = truth["scenarios"]
    if not isinstance(scenarios, list) or len(scenarios) != len(scopes):
        raise ValueError("Incomplete synthetic scenarios")
    scenario_keys = set()
    for row in scenarios:
        if not isinstance(row, dict) or set(row) != {
            "well",
            "site_or_scope",
            "difficulty",
            "seed",
            "latent_count",
            "missing_visit_count",
            "appearance",
        }:
            raise ValueError("Malformed synthetic scenario")
        k = row["well"], row["site_or_scope"]
        if (
            not all(isinstance(v, str) for v in k)
            or k not in scopes
            or k in scenario_keys
            or scopes[k]["difficulty"] != row["difficulty"]
            or any(
                type(row[x]) is not int or row[x] < 0
                for x in ("seed", "latent_count", "missing_visit_count")
            )
            or row["appearance"] != "localization and detection-QC proxy only"
        ):
            raise ValueError("Wrong synthetic scenario scope")
        scenario_keys.add(k)
    roster = {
        (g["well"], g["site_or_scope"], f["day"], d["detection_id"])
        for g in document["groups"]
        for f in g["frames"]
        for d in f["detections"]
    }
    if not isinstance(truth["labels"], list) or len(truth["labels"]) != len(roster):
        raise ValueError("Incomplete synthetic truth roster")
    labels, seen = {}, set()
    for row in truth["labels"]:
        if not isinstance(row, dict) or set(row) != {
            "well",
            "site_or_scope",
            "day",
            "detection_id",
            "identity",
        }:
            raise ValueError("Malformed synthetic truth row")
        k = _key(row)
        identity = row["identity"]
        if (
            type(row["day"]) is not int
            or not all(isinstance(v, str) for v in (*k[:2], k[3]))
            or k not in roster
            or k in labels
            or (
                identity is not None
                and (
                    not isinstance(identity, str)
                    or len(identity) != 31
                    or not identity.startswith("latent:")
                    or any(c not in "0123456789abcdef" for c in identity[7:])
                )
            )
        ):
            raise ValueError("Invalid/duplicate synthetic truth key or identity")
        if identity is not None and (*k[:3], identity) in seen:
            raise ValueError("Duplicate identity in one synthetic visit")
        if identity is not None:
            seen.add((*k[:3], identity))
        labels[k] = identity
    return labels


def _rates(c):
    def ratio(num, den):
        return c[num] / c[den] if c[den] else None

    return {
        **c,
        "precision": ratio("correct", "proposed"),
        "recall": ratio("correct", "true_opportunities"),
        "coverage": ratio("proposed", "eligible_anchors"),
        "abstention_rate": ratio("abstained", "eligible_anchors"),
        "complete_track_recall": ratio("correct_complete_tracks", "eligible_complete_tracks"),
    }


def score(predictions, labels, scenarios):
    """Score only after matching. Shared-QC adjacency and eligible-node tracks are separate."""
    methods = predictions["methods"]
    visits = {(v["well"], v["site_or_scope"], v["day"]): v for v in predictions["visits"]}
    scope_details = {(v["well"], v["site_or_scope"]): v for v in scenarios}
    scopes = sorted(scope_details)
    by_slot = defaultdict(list)
    frames = defaultdict(set)
    trajectories = defaultdict(set)
    for g in predictions["groups"]:
        for f in g["frames"]:
            if f["registration_qc"] != "pass" or f["status"] != "observed":
                continue
            for d in f["detections"]:
                if d["qc"] != "pass":
                    continue
                scope = g["well"], g["site_or_scope"]
                node = (*scope, f["day"], d["detection_id"])
                identity = labels[node]
                if identity is not None:
                    frames[node[:3]].add(identity)
                    trajectories[(*scope, identity)].add(f["day"])
    for row in predictions["links"]:
        by_slot[row["well"], row["site_or_scope"], row["from_day"]].append(row)
    totals, result_rows, failures, uncertainty_counts = {}, [], [], defaultdict(int)
    for method in methods:
        accum = dict.fromkeys(COUNTS, 0)
        correct_edges = defaultdict(set)
        for scope in scopes:
            scenario = scope_details[scope]
            for day, nxt in pairwise(DAYS):
                c = dict.fromkeys(COUNTS, 0)
                for row in by_slot[(*scope, day)]:
                    arm = row["arms"][method]
                    source = labels[(*scope, day, row["from_detection"])]
                    if not row["shared_qc"]:
                        c["blocked"] += 1
                        continue
                    c["eligible_anchors"] += 1
                    possible = source is not None and source in frames[(*scope, nxt)]
                    c["true_opportunities"] += possible
                    status = arm["status"]
                    correct = False
                    if status == "PROPOSED":
                        c["proposed"] += 1
                        target = labels[(*scope, nxt, arm["target"])]
                        correct = source is not None and source == target
                        c["correct" if correct else "incorrect"] += 1
                        if not correct and len(failures) < 350:
                            failures.append(
                                {
                                    "method": method,
                                    "well": scope[0],
                                    "site_or_scope": scope[1],
                                    "from_day": day,
                                    "to_day": nxt,
                                    "source_detection": row["from_detection"],
                                    "target_detection": arm["target"],
                                    "reason": arm["reason"],
                                    "class": "DISTRACTOR"
                                    if source is None or target is None
                                    else "WRONG_IDENTITY",
                                }
                            )
                        if arm["graph_status"] == "HYPOTHESIS_EDGE":
                            c["graph_edges"] += 1
                            if correct:
                                correct_edges[(*scope, source)].add((day, nxt))
                            if source is not None and target is not None and source != target:
                                c["identity_switches"] += 1
                        elif arm["graph_status"] == "UNRESOLVED_TARGET_COLLISION":
                            c["graph_collisions"] += 1
                    else:
                        name = {
                            "NO_CANDIDATE": "no_candidate",
                            "ABSTAINED": "abstained",
                            "NOT_EVALUATED": "not_evaluated",
                            "BLOCKED": "blocked",
                        }[status]
                        c[name] += 1
                    c["missed"] += bool(possible and not correct)
                    uncertainty = arm.get("uncertainty", "NOT_SCORED")
                    uncertainty_counts[method, uncertainty] += 1
                    if uncertainty in ("LOW", "MODERATE", "HIGH"):
                        c[f"uncertainty_{uncertainty.lower()}"] += 1
                for field in COUNTS:
                    accum[field] += c[field]
                result_rows.append(
                    {
                        "row_level": "transition",
                        "method": method,
                        "well": scope[0],
                        "site_or_scope": scope[1],
                        "from_day": day,
                        "to_day": nxt,
                        "difficulty": scenario["difficulty"],
                        "source_density": visits[(*scope, day)]["passing_detections"],
                        "registration_qc": visits[(*scope, day)]["registration_qc"]
                        + "/"
                        + visits[(*scope, nxt)]["registration_qc"],
                        "missing_visits": scenario["missing_visit_count"],
                        **_rates(c),
                    }
                )
            c = dict.fromkeys(COUNTS, 0)
            for key, present in trajectories.items():
                if key[:2] != scope:
                    continue
                edges = correct_edges[key]
                c["truth_trajectories"] += 1
                c["correct_fragments"] += len(present) - len(edges)
                full = len(present) == len(DAYS)
                c["eligible_complete_tracks"] += full
                c["correct_complete_tracks"] += bool(full and len(edges) == len(DAYS) - 1)
                for a, b in pairwise(sorted(present)):
                    if DAYS.index(b) - DAYS.index(a) > 1:
                        c["unavoidable_breaks"] += 1
                        c["gap_return_opportunities"] += 1
                    elif (a, b) not in edges:
                        c["added_breaks"] += 1
            for field in COUNTS:
                accum[field] += c[field]
            result_rows.append(
                {
                    "row_level": "site_trajectory",
                    "method": method,
                    "well": scope[0],
                    "site_or_scope": scope[1],
                    "from_day": None,
                    "to_day": None,
                    "difficulty": scenario["difficulty"],
                    "source_density": None,
                    "registration_qc": None,
                    "missing_visits": scenario["missing_visit_count"],
                    **_rates(c),
                }
            )
        totals[method] = _rates(accum)
    return (
        totals,
        result_rows,
        failures,
        {
            m: {u: n for (method, u), n in sorted(uncertainty_counts.items()) if method == m}
            for m in methods
        },
    )


def _write(path, value):
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8"
    ) as stream:
        json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")


def write_fixture(split, out):
    observations, truth = generate(split)
    output = private_output(out)
    _write(output / "observations.json", observations)
    _write(output / "truth.json", truth)
    return output


def run(input_path, truth_path, output_dir, *, expected_input_sha256, expected_truth_sha256):
    document, input_hash = _read_locked(input_path, expected_input_sha256)
    if not isinstance(document, dict) or document.get("evidence_type") != "SOFTWARE_FIXTURE_ONLY":
        raise ValueError("Authentic execution blocked")
    truth, truth_hash = _read_locked(truth_path, expected_truth_sha256)
    labels = validate_truth(document, truth)
    times = {}
    before = perf_counter()
    predictions = advanced.evaluate(document, timings=times)
    scoring = perf_counter()
    totals, rows, failures, uncertainty = score(predictions, labels, truth["scenarios"])
    elapsed = perf_counter()
    result = {
        "schema_version": "tmem.advanced_synthetic_tracking_benchmark.v1",
        "evidence_type": "SOFTWARE_FIXTURE_ONLY",
        "authentic_comparison": "NOT_EVALUATED",
        "frozen_production": "NOT_EVALUATED",
        "split": truth["split"],
        "seed": truth["seed"],
        "generator_version": truth["generator_version"],
        "observation_sha256": input_hash,
        "truth_sha256": truth_hash,
        "population_sha256": predictions["population_sha256"],
        "synthetic_input_provenance": document["provenance"],
        "options": predictions["options"],
        "options_sha256": _digest(predictions["options"]),
        "ablation_controls": {
            "C_PLUS_NO_TEMPORAL": "registration retained; temporal veto disabled",
            "C_PLUS_NO_REGISTRATION": "registration residual term disabled; temporal veto retained",
        },
        "implementation_sha256": {
            Path(f).name: hashlib.sha256(Path(f).read_bytes()).hexdigest()
            for f in (__file__, advanced.__file__, legacy.__file__, sparse.__file__)
        },
        "frozen_snapshot": sparse.baseline_snapshot(),
        "scenarios": sorted(truth["scenarios"], key=lambda s: (s["well"], s["site_or_scope"])),
        "totals": totals,
        "uncertainty_counts": uncertainty,
        "false_link_examples": failures,
        "graph": predictions["graph"],
        "visits": predictions["visits"],
        "method_definition": {
            "C_PLUS": "Cost = mean reciprocal-vector residual / vector gate + displacement / "
            "distance gate + 1 - reciprocal support / max neighbor count + density penalty × "
            "normalized neighbor-count mismatch + normalized displacement × capped local "
            "dispersion / dispersion cap. Unknown dispersion is retained as null and uses the "
            "declared finite fallback in the cost only; a unique reciprocal winner is required.",
            "D": "Nearest anchored non-collinear triples, normalized side ratios and chirality; "
            "ranked bounded proper-similarity consensus from reciprocal inliers; ambiguous "
            "models or weak support abstain. No affine invariance or registration rewrite.",
            "U": "Retain C+ only when support, residual-informed margin and other diagnostic "
            "agreement meet the fixed gate; HIGH/MODERATE/LOW are uncalibrated categories.",
        },
        "limits": [
            "No gap bridging; gap return counts are opportunities, not inferred identity.",
            "Graph identity switches exclude unlabeled distractor links; false links include them.",
            "Trajectory breaks are counted across observed eligible nodes; no biological loss inference.",
            "Registration uncertainty is a local centroid-residual proxy, not a calibrated probability.",
        ],
    }
    # Serialize before allocating output so malformed manifests cannot create a completion marker.
    json.dumps(result, allow_nan=False)
    output = private_output(output_dir, inputs=(input_path, truth_path))
    comparison = [{"method": m, **totals[m]} for m in predictions["methods"]]
    sparse._csv(output / "METHOD_COMPARISON.csv", comparison, ("method", *COUNTS, *RATES))
    sparse._csv(output / "MULTIWELL_SYNTHETIC_RESULTS.csv", rows, tuple(rows[0]))
    _write(output / "association_outcomes.json", predictions["links"])
    _write(
        output / "telemetry.json",
        {
            "method_or_phase_seconds": times,
            "matching_and_graph_seconds": scoring - before,
            "scoring_seconds": elapsed - scoring,
            "peak_process_rss": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "rss_unit": "bytes" if sys.platform == "darwin" else "KiB on Linux",
            "scope": "whole-process high-water mark; timing is excluded from deterministic benchmark manifest",
        },
    )
    result["deterministic_artifact_sha256"] = {
        name: hashlib.sha256((output / name).read_bytes()).hexdigest()
        for name in (
            "METHOD_COMPARISON.csv",
            "MULTIWELL_SYNTHETIC_RESULTS.csv",
            "association_outcomes.json",
        )
    }
    _write(output / "benchmark_manifest.json", result)
    return result
