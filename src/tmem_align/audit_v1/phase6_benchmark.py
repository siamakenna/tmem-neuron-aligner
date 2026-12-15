"""Independent synthetic observations, scoring, and a pre-evaluation SHA-256 lock."""

import copy
import hashlib
import json
import math
import platform
import random
import resource
import sys
from collections import Counter
from pathlib import Path
from time import perf_counter

import numpy as np

from ..source_context import PACKAGE, frozen_source_bytes
from . import advanced_tracking as advanced
from . import advanced_tracking_benchmark as phase5
from . import cohort_admission as admission
from . import longitudinal_diagnostics as legacy
from . import phase6_tracking as tracking
from . import sparse_tracking_benchmark as sparse
from .full_plate import private_output

INDEPENDENT = "phase6_independent"
HISTORICAL = "phase5_original"
BENCHMARKS = (INDEPENDENT, HISTORICAL)
SEEDS = {"development": 61738941, "heldout": 918761244}
TRUTH_SCHEMA = "tmem.phase6_independent_truth.v1"
MANIFEST_SCHEMA = "tmem.phase6_tracking_benchmark.v1"
LOCK_SCHEMA = "tmem.phase6_benchmark_lock.v1"
HISTORICAL_INPUTS = {
    "observations_sha256": "67fa2279f38cf92f778c204ca12d482a3f35103993dbc2862c7e7c6a903faad7",
    "truth_sha256": "5bccb2f3208eb3dfee2cba002fe57739f887b5f14e0448f158210639edcf9b2f",
}
PERTURBATIONS = (
    "reference",
    "stage_displacement",
    "rotation_and_scale",
    "nonuniform_shear",
    "registration_error",
    "viewport_loss",
    "jitter_dropout",
    "crowded_neighborhood_change",
    "soma_morphology",
    "multi_visit_gap",
    "repeated_motifs",
    "duplicate_like_detections",
)
SHAPE = (384, 384)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def _digest(value):
    return _sha(_bytes(value))


def _need(condition, reason):
    if not condition:
        raise ValueError(reason)


def _id(rng, prefix):
    return f"{prefix}:{rng.getrandbits(112):028x}"


def _initial_scene(rng, case):
    if case == "repeated_motifs":
        offsets = [(-18, -16), (0, 2), (17, -12), (11, 19), (-19, 22)]
        return [
            complex(x + dx + rng.uniform(-0.35, 0.35), y + dy + rng.uniform(-0.35, 0.35))
            for x, y in [(113, 132), (186, 132), (259, 132), (186, 213)]
            for dx, dy in offsets
        ]
    centers = [complex(rng.uniform(82, 301), rng.uniform(82, 301)) for _ in range(4)]
    points = [complex(rng.uniform(52, 331), rng.uniform(49, 329)) for _ in range(13)]
    spread = 13.0 if case == "crowded_neighborhood_change" else 26.0
    for _ in range(14 if case == "crowded_neighborhood_change" else 8):
        points.append(rng.choice(centers) + complex(rng.gauss(0, spread), rng.gauss(0, spread)))
    return points


def _soma_centroid(rng, magnitude):
    # A filled elliptical core plus an eccentric smaller lobe. Their areas
    # weight the offset of the visible centroid; no pixels/masks are simulated.
    a, b = rng.uniform(4, 9), rng.uniform(3, 6)
    c, d = rng.uniform(1, 4.5), rng.uniform(1, 3.5)
    angle = rng.uniform(-math.pi, math.pi)
    direction = complex(math.cos(angle), math.sin(angle))
    return (c * d) / (a * b + c * d) * (a + c) * magnitude * direction


def _camera(point, step, case, severity, displacement):
    cx, cy = point.real - 191.5, point.imag - 191.5
    phase = math.sin(step * 1.37)
    if case == "nonuniform_shear":
        # Spatially varying distortion, not a single global model.
        cx += severity * phase * (0.24 * cy + 0.0009 * cy * abs(cy))
        cy += severity * math.cos(step * 0.76) * (0.10 * cx + 0.0008 * cx * abs(cx))
    if case == "rotation_and_scale":
        rotation = complex(math.cos(0.32 * phase), math.sin(0.32 * phase))
        value = complex(cx, cy) * rotation * (1 + 0.19 * severity * math.cos(step))
    else:
        value = complex(cx, cy)
    return value + complex(191.5, 191.5) + displacement


def _source(identifier, frame_id, container, selector):
    return {
        "id": identifier,
        "sha256": _sha(container.encode()),
        "channel": "488",
        "frame_id": frame_id,
        "shape_yx": list(SHAPE),
        "container_id": container,
        "selector": selector,
        "path": f"synthetic://phase6/{container}",
    }


def generate(split):
    """Build a stochastic scene and a separately keyed truth roster; no comparator is called."""
    _need(split in SEEDS, "Unknown independent synthetic split")
    primary = random.Random(SEEDS[split])
    namespace = "D" if split == "development" else "K"
    document = {
        "schema_version": sparse.SCHEMA,
        "evidence_type": "SOFTWARE_FIXTURE_ONLY",
        "provenance": {
            "run_id": f"phase6-independent-{split}-v1",
            "config_id": "phase6-camera-observation-v1",
            "config_sha256": _digest({"generator": 1, "split": split, "seed": SEEDS[split]}),
            "version": "1",
            "receipt_id": f"invented-independent-{split}",
        },
        "selection": {
            "case_ids": [],
            "limits": "Independently simulated structural centroids only",
        },
        "sources": [],
        "groups": [],
    }
    labels, scenarios = [], []
    for index, case in enumerate(PERTURBATIONS):
        local = random.Random(primary.getrandbits(64))
        opaque = random.Random(primary.getrandbits(64))
        hidden = random.Random(primary.getrandbits(64))
        well = f"{namespace}{1 + max(index - 1, 0):02}"
        site = _id(opaque, f"fixture-{namespace}")
        acquisition = _id(hidden, f"synthetic-acquisition-{namespace}")
        case_id, common = _id(opaque, "case"), _id(opaque, "registered")
        document["selection"]["case_ids"].append(case_id)
        severity = 1.0 if split == "development" else 1.16
        grade = "reference" if index == 0 else ("stress" if index in (3, 5, 6, 10) else "challenge")
        world = _initial_scene(local, case)
        identities = [_id(hidden, "latent") for _ in world]
        frames = []
        for visit, day in enumerate(sparse.DAYS):
            elapsed = day - sparse.DAYS[visit - 1] if visit else 0
            step_noise = math.sqrt(elapsed) * (0.38 if case == "reference" else 0.84)
            if case == "repeated_motifs":
                step_noise *= 0.24
            world = [
                p + complex(local.gauss(0, step_noise), local.gauss(0, step_noise)) for p in world
            ]
            frame = {
                "day": day,
                "time_index": visit,
                "status": "observed",
                "registration_qc": "pass",
                "flags": [],
                "detections": [],
            }
            frames.append(frame)
            if case == "multi_visit_gap" and visit in (3, 4, 5):
                frame.update(status="missing", registration_qc="missing")
                continue
            if case == "registration_error" and visit in (2, 6):
                frame["registration_qc"] = "fail" if visit == 2 else "unclear"
            motion = complex(local.gauss(0, 2.2), local.gauss(0, 2.2))
            if case == "stage_displacement":
                motion += severity * complex(
                    56 * math.sin(visit * 1.17), 39 * math.sin(visit * 1.61)
                )
            if case == "viewport_loss":
                motion += severity * complex(115 * math.sin(visit * 0.97), 48 * math.cos(visit))
            if case == "registration_error":
                motion += severity * complex(local.gauss(0, 10.0), local.gauss(0, 10.0))
            if case == "repeated_motifs":
                motion += (visit % 2) * complex(73.0, 0)
            original_id, registered_id = _id(opaque, "raw"), _id(opaque, "derived")
            raw_frame = _id(opaque, "detector")
            selector = f"series=0;scene=NA;position=0;t={visit};z=0;c=0"
            raw, derived = f"{site}:raw-stack", f"{site}:registered-stack"
            document["sources"].extend(
                (
                    _source(original_id, raw_frame, raw, selector),
                    _source(registered_id, common, derived, selector),
                )
            )
            frame.update(
                original_source_id=original_id,
                original_frame_id=raw_frame,
                registered_source_id=registered_id,
                registered_frame_id=common,
                transform={
                    "schema_version": "tmem.spatial_transform.v1",
                    "source_frame": raw_frame,
                    "destination_frame": common,
                    "source_image_ids": [original_id],
                    "destination_image_ids": [registered_id],
                    "source_shape_yx": list(SHAPE),
                    "destination_shape_yx": list(SHAPE),
                    "convention": "COLUMN_HOMOGENEOUS_XY",
                    "units": "pixels",
                    "matrix": copy.deepcopy(sparse.IDENTITY),
                    "evidence": "synthetic reported common frame; residuals are simulated",
                    "assurance": "AUTHENTICATED_SOFTWARE_FIXTURE_ONLY",
                },
            )
            hits = []
            for neuron, p in enumerate(world):
                dropout = (
                    0.27
                    if case == "jitter_dropout"
                    else (
                        0.25
                        if case == "crowded_neighborhood_change" and visit in (3, 5, 7)
                        else 0.0
                    )
                )
                if local.random() < dropout * severity:
                    continue
                morphology = 3.3 * severity if case == "soma_morphology" else 0.32
                noise = 4.4 * severity if case == "jitter_dropout" else 0.56
                z = _camera(p, visit, case, severity, motion) + _soma_centroid(local, morphology)
                z += complex(local.gauss(0, noise), local.gauss(0, noise))
                if 1 <= z.real < SHAPE[1] - 1 and 1 <= z.imag < SHAPE[0] - 1:
                    qc = "fail" if case == "jitter_dropout" and local.random() < 0.13 else "pass"
                    hits.append((z, identities[neuron], qc))
                    if case == "duplicate_like_detections" and (visit + 2 * neuron) % 11 == 0:
                        hits.append((z + complex(0.8, 0.4), None, "pass"))
            if case in {"jitter_dropout", "crowded_neighborhood_change", "viewport_loss"}:
                hits.append((complex(local.uniform(37, 348), local.uniform(37, 348)), None, "pass"))
            opaque.shuffle(hits)
            for z, identity, qc in hits:
                identifier = _id(opaque, "detection")
                frame["detections"].append(
                    {
                        "detection_id": identifier,
                        "neuron_candidate_id": _id(opaque, "candidate"),
                        "source_id": registered_id,
                        "frame_id": common,
                        "x_px": round(z.real, 6),
                        "y_px": round(z.imag, 6),
                        "channel": "488",
                        "qc": qc,
                        "flags": [],
                    }
                )
                labels.append(
                    {
                        "well": well,
                        "site_or_scope": site,
                        "day": day,
                        "detection_id": identifier,
                        "identity": identity,
                    }
                )
        document["groups"].append(
            {
                "well": well,
                "site_or_scope": site,
                "site_kind": "fixture",
                "case_id": case_id,
                "difficulty": "blind-fixture",
                "coordinate_frame": common,
                "units": "pixels",
                "shape_yx": list(SHAPE),
                "frames": frames,
            }
        )
        scenarios.append(
            {
                "well": well,
                "site_or_scope": site,
                "acquisition_group": acquisition,
                "perturbation": case,
                "severity": grade,
            }
        )
    document = sparse.validate_bundle(document)
    return document, {
        "schema_version": TRUTH_SCHEMA,
        "split": split,
        "generator_version": 1,
        "population_sha256": sparse.population_digest(document),
        "scenarios": sorted(scenarios, key=lambda row: (row["well"], row["site_or_scope"])),
        "labels": sorted(labels, key=phase5._key),
    }


def _scopes(document):
    return {(g["well"], g["site_or_scope"]): g for g in document["groups"]}


def _describe(document, metadata):
    groups = _scopes(document)
    return [
        {
            **row,
            "difficulty": row["perturbation"],
            "missing_visit_count": len(sparse.DAYS)
            - sum(
                f["status"] == "observed"
                for f in groups[(row["well"], row["site_or_scope"])]["frames"]
            ),
        }
        for row in metadata
    ]


def validate_truth(document, truth, split):
    """Validate the exact per-detection roster and source-separated scenario declarations."""
    keys = {
        "schema_version",
        "split",
        "generator_version",
        "population_sha256",
        "scenarios",
        "labels",
    }
    _need(isinstance(truth, dict) and set(truth) == keys, "Wrong independent truth envelope")
    _need(
        split in SEEDS
        and truth["split"] == split
        and truth["schema_version"] == TRUTH_SCHEMA
        and type(truth["generator_version"]) is int
        and truth["generator_version"] == 1,
        "Wrong independent split or truth type",
    )
    _need(
        document["evidence_type"] == "SOFTWARE_FIXTURE_ONLY"
        and "baseline" not in document
        and document["provenance"]["run_id"] == f"phase6-independent-{split}-v1"
        and truth["population_sha256"] == sparse.population_digest(document),
        "Wrong independent observation population",
    )
    scopes = _scopes(document)
    _need(
        all(len(g["frames"]) == len(sparse.DAYS) for g in scopes.values()), "Missing declared visit"
    )
    meta = truth["scenarios"]
    _need(isinstance(meta, list) and len(meta) == len(scopes), "Incomplete scenario roster")
    seen, acquisitions, perturbations = set(), set(), set()
    for row in meta:
        _need(
            isinstance(row, dict)
            and set(row)
            == {"well", "site_or_scope", "acquisition_group", "perturbation", "severity"}
            and all(sparse._identifier(v) for v in row.values()),
            "Malformed scenario",
        )
        scope, aid = (row["well"], row["site_or_scope"]), row["acquisition_group"]
        _need(
            scope in scopes
            and scope not in seen
            and aid not in acquisitions
            and row["perturbation"] in PERTURBATIONS
            and row["perturbation"] not in perturbations
            and row["severity"] in ("reference", "stress", "challenge"),
            "Conflicting scenario or acquisition scope",
        )
        seen.add(scope)
        acquisitions.add(aid)
        perturbations.add(row["perturbation"])
    _need(perturbations == set(PERTURBATIONS), "Incomplete perturbation coverage")
    roster = {
        (w, s, f["day"], d["detection_id"])
        for (w, s), g in scopes.items()
        for f in g["frames"]
        for d in f["detections"]
    }
    labels, visits, owners = {}, set(), {}
    _need(
        isinstance(truth["labels"], list) and len(truth["labels"]) == len(roster),
        "Incomplete detection truth",
    )
    for row in truth["labels"]:
        _need(
            isinstance(row, dict)
            and set(row) == {"well", "site_or_scope", "day", "detection_id", "identity"},
            "Malformed truth row",
        )
        key, identity = phase5._key(row), row["identity"]
        _need(
            type(key[2]) is int
            and all(isinstance(k, str) for k in (*key[:2], key[3]))
            and key in roster
            and key not in labels,
            "Foreign or duplicate truth detection",
        )
        if identity is not None:
            _need(
                isinstance(identity, str)
                and identity.startswith("latent:")
                and len(identity) == 35
                and all(c in "0123456789abcdef" for c in identity[7:]),
                "Malformed opaque identity",
            )
            visit = (*key[:3], identity)
            _need(
                visit not in visits and owners.setdefault(identity, key[:2]) == key[:2],
                "Duplicate visit identity or cross-scope identity ownership",
            )
            visits.add(visit)
        labels[key] = identity
    return labels, _describe(document, sorted(meta, key=lambda r: (r["well"], r["site_or_scope"])))


def write_fixture(split, out):
    observation, truth = generate(split)
    out = private_output(out)
    phase5._write(out / "observations.json", observation)
    phase5._write(out / "truth.json", truth)


def implementation():
    """Pin project code involved in evaluation and the frozen config, not observed sources."""
    modules = [
        __file__,
        tracking.__file__,
        phase5.__file__,
        advanced.__file__,
        legacy.__file__,
        sparse.__file__,
        admission.__file__,
        PACKAGE / "audit_v1/full_plate.py",
        PACKAGE / "source_context.py",
    ]
    frozen = (
        "scripts/run_phase6_tracking.py",
        admission.TRACKER_PATH,
        admission.CONFIG_PATH,
        "src/tmem_align/register.py",
    )
    return {
        **{
            f"src/tmem_align/{Path(path).relative_to(PACKAGE).as_posix()}": _sha(Path(path).read_bytes())
            for path in modules
        },
        **{path: _sha(frozen_source_bytes(path)) for path in frozen},
    }


def options():
    return {
        "methods": list(tracking.METHODS),
        "phase5": advanced.OPTIONS,
        "affine_rescue": tracking.OPTIONS,
        "distance_px": legacy.DISTANCE_PX,
        "ambiguity_margin_px": legacy.AMBIGUITY_PX,
        "review_policy": "development-only; holdouts reported whether recommended or not",
    }


def _generated_hashes(split):
    obs, truth = generate(split)
    return {"observations_sha256": _digest(obs), "truth_sha256": _digest(truth)}


def _recommend(totals):
    old, new = totals["D"], totals[tracking.RESCUE]
    fields = ("correct", "incorrect", "correct_complete_tracks")
    _need(
        all(
            isinstance(row, dict) and all(type(row.get(k)) is int and row[k] >= 0 for k in fields)
            for row in (old, new)
        ),
        "Development totals invalid",
    )
    delta = {k: new[k] - old[k] for k in fields}
    return {
        "status": (
            "RECOMMENDED_FOR_SYNTHETIC_EVALUATION"
            if delta["correct"] > 0
            and delta["incorrect"] <= 0
            and delta["correct_complete_tracks"] >= 0
            else "EXPERIMENTAL_NOT_RECOMMENDED"
        ),
        "delta_vs_D": delta,
    }


def write_lock(
    development_path,
    out,
    *,
    expected_development_manifest_sha256,
    heldout_observations_sha256,
    heldout_truth_sha256,
    historical_observations_sha256,
    historical_truth_sha256,
):
    development, digest = admission._read_locked(
        development_path, expected_development_manifest_sha256
    )
    hashes = {
        "observations_sha256": heldout_observations_sha256,
        "truth_sha256": heldout_truth_sha256,
    }
    historical = {
        "observations_sha256": historical_observations_sha256,
        "truth_sha256": historical_truth_sha256,
    }
    impl, opts = implementation(), options()
    _need(
        isinstance(development, dict)
        and development.get("schema_version") == MANIFEST_SCHEMA
        and development.get("evidence_type") == "SOFTWARE_FIXTURE_ONLY"
        and development.get("benchmark_id") == INDEPENDENT
        and development.get("split") == "development"
        and development.get("implementation_sha256") == impl
        and development.get("options") == opts
        and development.get("inputs") == _generated_hashes("development")
        and isinstance(development.get("totals"), dict)
        and set(development["totals"]) == set(tracking.METHODS),
        "Development manifest does not match independent inputs, methods and pinned code",
    )
    _need(
        historical == HISTORICAL_INPUTS, "Historical input does not match pinned Phase 5 checkpoint"
    )
    _need(
        hashes == _generated_hashes("heldout"),
        "Independent holdout digest does not match fixed generator",
    )
    recommendation = _recommend(development["totals"])
    _need(
        development.get("development_recommendation") == recommendation,
        "Development recommendation mismatch",
    )
    lock = {
        "schema_version": LOCK_SCHEMA,
        "implementation_sha256": impl,
        "options": opts,
        "options_sha256": _digest(opts),
        "development_manifest_sha256": digest,
        "development_recommendation": recommendation,
        "holdout_inputs": {INDEPENDENT: hashes, HISTORICAL: historical},
    }
    output = private_output(out, inputs=(development_path,))
    phase5._write(output / "benchmark_lock.json", lock)
    return lock


def _verify_lock(lock, benchmark, inputs, impl, opts):
    _need(
        isinstance(lock, dict)
        and set(lock)
        == {
            "schema_version",
            "implementation_sha256",
            "options",
            "options_sha256",
            "development_manifest_sha256",
            "development_recommendation",
            "holdout_inputs",
        }
        and lock["schema_version"] == LOCK_SCHEMA
        and lock["implementation_sha256"] == impl
        and lock["options"] == opts
        and lock["options_sha256"] == _digest(opts)
        and sparse._digest(lock["development_manifest_sha256"])
        and isinstance(lock["holdout_inputs"], dict)
        and set(lock["holdout_inputs"]) == set(BENCHMARKS)
        and lock["holdout_inputs"][HISTORICAL] == HISTORICAL_INPUTS
        and lock["holdout_inputs"][INDEPENDENT] == _generated_hashes("heldout")
        and lock["holdout_inputs"][benchmark] == inputs,
        "Input or implementation does not match benchmark lock",
    )
    rec = lock["development_recommendation"]
    _need(
        isinstance(rec, dict)
        and set(rec) == {"status", "delta_vs_D"}
        and rec["status"]
        in ("RECOMMENDED_FOR_SYNTHETIC_EVALUATION", "EXPERIMENTAL_NOT_RECOMMENDED")
        and isinstance(rec["delta_vs_D"], dict)
        and set(rec["delta_vs_D"]) == {"correct", "incorrect", "correct_complete_tracks"}
        and all(type(v) is int for v in rec["delta_vs_D"].values()),
        "Malformed development recommendation",
    )


def _diagnostic_comparisons(prediction, labels, scenarios):
    scoped = {(r["well"], r["site_or_scope"]): r["perturbation"] for r in scenarios}
    breakdown = {}
    controls = (("U", "C_PLUS"), ("C_PLUS", "C_PLUS_NO_TEMPORAL"))
    for perturbation in sorted(set(scoped.values()) | {"all"}):
        rows = [
            r
            for r in prediction["links"]
            if r["shared_qc"]
            and (perturbation == "all" or scoped[r["well"], r["site_or_scope"]] == perturbation)
        ]
        summary = {}
        for name in ("C", "C_PLUS"):
            left_right = [(r["arms"]["D"], r["arms"][name]) for r in rows]
            counts = Counter(f"{a['status']}/{b['status']}" for a, b in left_right)
            summary[f"D_vs_{name}"] = {
                "status_pairs": dict(sorted(counts.items())),
                "different_proposed_target": sum(
                    a["status"] == b["status"] == "PROPOSED" and a["target"] != b["target"]
                    for a, b in left_right
                ),
            }
        for name, base in controls:
            counts = Counter(correct=0, incorrect=0)
            for r in rows:
                a, b = r["arms"][name], r["arms"][base]
                if a["status"] == "PROPOSED" or b["status"] != "PROPOSED":
                    continue
                scope = r["well"], r["site_or_scope"]
                src = labels[(*scope, r["from_day"], r["from_detection"])]
                dst = labels[(*scope, r["to_day"], b["target"])]
                counts["correct" if src is not None and src == dst else "incorrect"] += 1
            summary[f"{name}_withheld_vs_{base}"] = dict(counts)
        summary["D_cap"] = dict(
            sorted(
                Counter(
                    r["arms"]["D"]["status"]
                    for r in rows
                    if r["arms"]["D"].get("hypothesis_cap_reached")
                ).items()
            )
        )
        breakdown[perturbation] = summary
    return breakdown


def run(
    observations_path,
    truth_path,
    out,
    *,
    benchmark,
    split,
    expected_observations_sha256,
    expected_truth_sha256,
    lock_path=None,
    expected_lock_sha256=None,
):
    """Evaluate exact locked files; no authentic receipts can reach matching here."""
    _need(benchmark in BENCHMARKS and split in SEEDS, "Unknown benchmark or split")
    _need(benchmark == INDEPENDENT or split == "heldout", "Historical replay is heldout only")
    locked = split != "development"
    _need(
        (lock_path is not None and expected_lock_sha256 is not None)
        if locked
        else (lock_path is None and expected_lock_sha256 is None),
        "Holdout requires a distinct exact code/input lock",
    )
    before = perf_counter()
    document, obs_hash = admission._read_locked(observations_path, expected_observations_sha256)
    truth, truth_hash = admission._read_locked(truth_path, expected_truth_sha256)
    impl, opts = implementation(), options()
    inputs = {"observations_sha256": obs_hash, "truth_sha256": truth_hash}
    lock_hash, lock = None, None
    if locked:
        lock, lock_hash = admission._read_locked(lock_path, expected_lock_sha256)
        _verify_lock(lock, benchmark, inputs, impl, opts)
    document = sparse.validate_bundle(document)
    _need(
        document["evidence_type"] == "SOFTWARE_FIXTURE_ONLY",
        "Authentic input requires admission adapter",
    )
    if benchmark == INDEPENDENT:
        labels, scenarios = validate_truth(document, truth, split)
    else:
        _need(
            inputs == HISTORICAL_INPUTS and truth.get("split") == "heldout",
            "Historical checkpoint lock mismatch",
        )
        labels = phase5.validate_truth(document, truth)
        scenarios = _describe(
            document,
            [
                {
                    "well": r["well"],
                    "site_or_scope": r["site_or_scope"],
                    "perturbation": r["difficulty"],
                    "severity": "historical",
                    "acquisition_group": "historical-fixture:" + r["site_or_scope"],
                }
                for r in truth["scenarios"]
            ],
        )
    validated = perf_counter()
    times = {}
    prediction = tracking.evaluate(document, timings=times)
    matched = perf_counter()
    totals, rows, failures, uncertainty = phase5.score(prediction, labels, scenarios)
    stratified = _diagnostic_comparisons(prediction, labels, scenarios)
    caps = Counter(
        (r["well"], r["site_or_scope"], r["from_day"], name)
        for r in prediction["links"]
        if r["shared_qc"]
        for name, arm in r["arms"].items()
        if arm.get("hypothesis_cap_reached")
    )
    meta = {(s["well"], s["site_or_scope"]): s for s in scenarios}
    for r in rows:
        scenario = meta[r["well"], r["site_or_scope"]]
        r.update(
            benchmark_id=benchmark,
            split=split,
            acquisition_group=scenario["acquisition_group"],
            perturbation=scenario["perturbation"],
            severity=scenario["severity"],
            hypothesis_cap_count=caps[r["well"], r["site_or_scope"], r["from_day"], r["method"]],
        )
    scored = perf_counter()
    method_rows = [
        dict(benchmark_id=benchmark, split=split, method=name, **counts)
        for name, counts in totals.items()
    ]
    artifacts = {
        "method_rows.json": method_rows,
        "result_rows.json": rows,
        "association_outcomes.json": prediction["links"],
        "track_hypotheses.json": prediction["graph"],
    }
    manifest = {
        "schema_version": MANIFEST_SCHEMA,
        "evidence_type": "SOFTWARE_FIXTURE_ONLY",
        "authentic_comparison": "NOT_EVALUATED",
        "frozen_production": "NOT_EVALUATED",
        "benchmark_id": benchmark,
        "split": split,
        "inputs": inputs,
        "population_sha256": prediction["population_sha256"],
        "benchmark_lock_sha256": lock_hash,
        "implementation_sha256": impl,
        "options": opts,
        "options_sha256": _digest(opts),
        "development_recommendation": _recommend(totals)
        if lock is None
        else lock["development_recommendation"],
        "scenarios": scenarios,
        "totals": totals,
        "uncertainty_counts": uncertainty,
        "comparisons": stratified,
        "failure_examples": failures,
        "visits": prediction["visits"],
        "input_counts": {
            "wells": len({g["well"] for g in document["groups"]}),
            "locations": len(document["groups"]),
            "acquisition_groups": len(scenarios),
            "scheduled_visits": len(document["groups"]) * len(sparse.DAYS),
            "scheduled_transitions": len(document["groups"]) * (len(sparse.DAYS) - 1),
            "observed_visits": sum(v["visit_status"] == "observed" for v in prediction["visits"]),
            "eligible_pairs": len(tracking.eligible_pairs(document["groups"])[0]),
            "detections": len(labels),
        },
        "deterministic_artifact_sha256": {
            name: _digest(value) for name, value in artifacts.items()
        },
    }
    telemetry = {
        "validation_seconds": validated - before,
        "matching_seconds": matched - validated,
        "scoring_seconds": scored - matched,
        "by_method_or_shared_phase_seconds": times,
        "max_rss": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "max_rss_units": "bytes" if sys.platform == "darwin" else "KiB",
        "python": platform.python_version(),
        "numpy": np.__version__,
    }
    _bytes(manifest)
    source_paths = (
        (observations_path, truth_path, lock_path) if locked else (observations_path, truth_path)
    )
    output = private_output(out, inputs=source_paths)
    for name, value in artifacts.items():
        phase5._write(output / name, value)
    phase5._write(output / "telemetry.json", telemetry)
    phase5._write(output / "benchmark_manifest.json", manifest)
    return manifest
