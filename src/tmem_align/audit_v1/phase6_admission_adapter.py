"""Exact written-clearance gate for local 488 metadata-only diagnostics."""

from collections import Counter
from itertools import pairwise
from pathlib import Path

from . import advanced_tracking_benchmark as phase5
from . import cohort_admission as admission
from . import phase6_benchmark as benchmark
from . import phase6_tracking as tracking
from . import sparse_tracking_benchmark as sparse
from .full_plate import private_output

AUTHORIZATION_SCHEMA = "tmem.phase6_local_clearance.v1"
ADAPTER_SCHEMA = "tmem.phase6_admitted_diagnostics.v1"
KINDS = {
    "fixture": ("SOFTWARE_FIXTURE_ONLY", "FIXTURE_CONTROL_ONLY"),
    "authentic": ("AUTHENTIC_SOURCE_METADATA", "LOCAL_488_METADATA_ONLY"),
}
APPROVAL_KEYS = {
    "schema_version",
    "decision",
    "purpose",
    "evidence_type",
    "receipt_id",
    "authority_ref",
    "experiment_id",
    "plate_id",
    "bundle_sha256",
    "evidence_sha256",
    "sources",
}
SOURCE_FIELDS = (
    "well",
    "site_or_scope",
    "day",
    "role",
    "acquisition_id",
    "id",
    "frame_id",
    "container_id",
    "selector",
    "sha256",
    "path",
)
EPOCHS = {"early": (8, 12, 16), "middle": (20, 25, 29), "late": (32, 36, 39)}
SAMPLE_CATEGORIES = ("crowded", "registration_blocked", "uncertain_or_disagreement", "fragmented")
PLACEHOLDERS = {"TBD", "TODO", "PLACEHOLDER", "REDACTED", "INSERT", "PENDING"}


def _need(condition, reason):
    if not condition:
        raise ValueError(reason)


def _custody_reference(value):
    return (
        admission._known(value) and value.upper() not in PLACEHOLDERS and not value.startswith("<")
    )


def _source_rows(bundle, visits):
    """Project exact locked canonical declarations; locators are opaque and never opened."""
    sources = {(r["id"], r["frame_id"]): r for r in bundle["sources"]}
    by_key = {(v["well"], v["site_or_scope"], v["day"]): v for v in visits}
    rows, used, aliases = [], set(), {}
    indexed_locators, original_digests = {}, {}
    for group in bundle["groups"]:
        w, site = group["well"], group["site_or_scope"]
        for frame in group["frames"]:
            if frame["status"] != "observed":
                continue
            key = w, site, frame["day"]
            visit = by_key[key]
            _need(
                admission._known(visit["acquisition_id"])
                and set(visit["checks"]) == set(admission.CHECKS)
                and all(c["status"] == "VERIFIED" for c in visit["checks"].values())
                and set(visit["reasons"]) <= {"REGISTRATION_QC_FAILED", "REGISTRATION_QC_UNCLEAR"},
                "Observed visit lacks independently verified provenance or authorization",
            )
            for role in ("original", "registered"):
                source_key = frame[f"{role}_source_id"], frame[f"{role}_frame_id"]
                source = sources[source_key]
                used.add(source_key)
                _need(
                    admission._selector(source)
                    and admission._known(source.get("container_id"))
                    and admission._known(source.get("path")),
                    "Observed source missing canonical selector, container or locator",
                )
                alias = visit["acquisition_id"], source["sha256"], source["selector"]
                _need(
                    aliases.setdefault(alias, key) == key,
                    "Conflicting physical acquisition observation ownership",
                )
                indexed_locator = source["path"], source["selector"]
                binding = key, source["sha256"]
                _need(
                    indexed_locators.setdefault(indexed_locator, binding) == binding,
                    "Conflicting indexed locator observation ownership or digest",
                )
                if role == "original":
                    indexed_digest = source["sha256"], source["selector"]
                    _need(
                        original_digests.setdefault(indexed_digest, key) == key,
                        "Conflicting original indexed digest observation ownership",
                    )
                rows.append(
                    dict(
                        well=w,
                        site_or_scope=site,
                        day=frame["day"],
                        role=role,
                        acquisition_id=visit["acquisition_id"],
                        **{k: source[k] for k in SOURCE_FIELDS[5:]},
                    )
                )
    _need(used == set(sources), "Unexpected source outside declared observed lineage")
    return rows


def _scope_sources(rows):
    _need(isinstance(rows, list) and rows, "Written clearance requires a nonempty source roster")
    result = set()
    for row in rows:
        _need(
            isinstance(row, dict)
            and set(row) == set(SOURCE_FIELDS)
            and type(row["day"]) is int
            and row["day"] in sparse.DAYS
            and row["role"] in ("original", "registered")
            and all(admission._known(row[field]) for field in SOURCE_FIELDS if field != "day"),
            "Invalid written clearance source row",
        )
        key = tuple(row[field] for field in SOURCE_FIELDS)
        _need(key not in result, "Duplicate written clearance source row")
        result.add(key)
    return result


def _authorize(authorization, bundle, gate, bundle_hash, evidence_hash, purpose):
    _need(
        isinstance(authorization, dict) and set(authorization) == APPROVAL_KEYS,
        "Wrong written clearance envelope",
    )
    _need(
        authorization["schema_version"] == AUTHORIZATION_SCHEMA
        and authorization["decision"] == "APPROVED"
        and authorization["purpose"] == purpose
        and authorization["evidence_type"] == bundle["evidence_type"]
        and authorization["experiment_id"] == gate["experiment_id"]
        and authorization["plate_id"] == gate["plate_id"]
        and authorization["bundle_sha256"] == bundle_hash
        and authorization["evidence_sha256"] == evidence_hash
        and _custody_reference(authorization["receipt_id"])
        and _custody_reference(authorization["authority_ref"]),
        "Written clearance does not cover this exact packet or purpose",
    )
    expected = _source_rows(bundle, gate["visits"])
    _need(
        _scope_sources(authorization["sources"]) == _scope_sources(expected),
        "Written clearance does not match exact original/registered source roster",
    )
    for visit in gate["visits"]:
        if visit["frame_status"] == "observed":
            check = visit["checks"]["exact_local_488_authorization"]
            _need(
                check["status"] == "VERIFIED"
                and check["receipt_ref"] == authorization["receipt_id"],
                "Phase 3 authorization receipt does not match written clearance",
            )
    return expected


def _review_queue(gate, prediction, sources):
    """Choose bounded strata; the returned queue contains no proposed links or labels."""
    source_lookup = {
        (r["well"], r["site_or_scope"], r["day"]): r["id"]
        for r in sources
        if r["role"] == "registered"
    }
    scope_groups = {(g["well"], g["site_or_scope"]): g for g in prediction["groups"]}
    visits = {(v["well"], v["site_or_scope"], v["day"]): v for v in prediction["visits"]}
    eligible_pairs = {tuple(p) for p in gate["admitted_pairs"]}
    ledger = {}
    for row in prediction["links"]:
        if not row["shared_qc"]:
            continue
        key = row["well"], row["site_or_scope"], row["from_day"], row["to_day"]
        arms = [row["arms"][m] for m in prediction["methods"] if m != "A"]
        ambiguous = (
            any(a["status"] == "ABSTAINED" or a.get("uncertainty") == "HIGH" for a in arms)
            or len({a["target"] for a in arms if a["status"] == "PROPOSED"}) > 1
        )
        broken = row["arms"]["D"]["graph_status"] != "HYPOTHESIS_EDGE"
        ledger.setdefault(key, []).append((row["from_detection"], ambiguous, broken))
    reports, items = [], {}
    for scope in sorted(scope_groups):
        for epoch, days in EPOCHS.items():
            available = []
            for a, b in pairwise(sparse.DAYS):
                key = (*scope, a, b)
                if a not in days:
                    continue
                if key in eligible_pairs:
                    density = visits[(*scope, a)]["passing_detections"]
                    for anchor, ambiguous, broken in ledger.get(key, []):
                        available.append((a, b, anchor, density >= 16, False, ambiguous, broken))
                elif any(
                    visits[(*scope, day)]["disposition"] == "REGISTRATION_QC_BLOCKED"
                    for day in (a, b)
                ):
                    available.append((a, b, None, False, True, False, False))
            selected = []
            for category, index in (
                ("balanced", None),
                *zip(SAMPLE_CATEGORIES, range(3, 7), strict=True),
            ):
                pool = [r for r in available if (r[2] is not None if index is None else r[index])]
                reports.append(
                    {
                        "well": scope[0],
                        "site_or_scope": scope[1],
                        "epoch": epoch,
                        "category": category,
                        "available": len(pool),
                        "selected": min(len(pool), 1),
                    }
                )
                if pool:
                    selected.append(min(pool, key=lambda row: (row[0], row[1], row[2] or "")))
            for a, b, anchor, *_ in selected:
                key = (*scope, a, b, anchor)
                items[key] = {
                    "well": scope[0],
                    "site_or_scope": scope[1],
                    "epoch": epoch,
                    "review_type": "ADJACENT_VISIT_PAIR",
                    "from_day": a,
                    "to_day": b,
                    "anchor_detection": anchor,
                    "from_registered_source": source_lookup.get((*scope, a)),
                    "to_registered_source": source_lookup.get((*scope, b)),
                }
        scope_anchors = [
            (key[2], anchor)
            for key, rows in ledger.items()
            if key[:2] == scope
            for anchor, _, _ in rows
        ]
        reports.append(
            {
                "well": scope[0],
                "site_or_scope": scope[1],
                "epoch": "full",
                "category": "trajectory",
                "available": len(scope_anchors),
                "selected": min(1, len(scope_anchors)),
            }
        )
        if scope_anchors:
            a, anchor = min(scope_anchors)
            items[(*scope, a, None, anchor)] = {
                "well": scope[0],
                "site_or_scope": scope[1],
                "epoch": "full",
                "review_type": "LONGITUDINAL_TRACK",
                "anchor_day": a,
                "anchor_detection": anchor,
                "visit_sources": [
                    {"day": day, "registered_source": source_lookup.get((*scope, day))}
                    for day in sparse.DAYS
                ],
            }
    return {
        "labels_included": False,
        "predictions_included": False,
        "rows": [
            items[key] for key in sorted(items, key=lambda k: (*k[:3], k[3] or -1, k[4] or ""))
        ],
    }, reports


def _load_admitted(
    bundle_path,
    evidence_path,
    authorization_path,
    *,
    mode,
    expected_bundle_sha256,
    expected_evidence_sha256,
    expected_authorization_sha256,
    experimental_affine=False,
):
    """Read and admit one exact packet before any comparator is called."""
    _need(mode in KINDS, "Explicit fixture or authentic mode required")
    _need(type(experimental_affine) is bool, "Experimental affine opt-in must be boolean")
    authorization, authorization_hash = admission._read_locked(
        authorization_path, expected_authorization_sha256
    )
    bundle, bundle_hash = admission._read_locked(bundle_path, expected_bundle_sha256)
    evidence, evidence_hash = admission._read_locked(evidence_path, expected_evidence_sha256)
    return _admit_locked_documents(
        bundle,
        evidence,
        authorization,
        mode=mode,
        bundle_hash=bundle_hash,
        evidence_hash=evidence_hash,
        authorization_hash=authorization_hash,
        experimental_affine=experimental_affine,
    )


def _evaluate_packet(bundle, evidence, kind):
    _need(
        isinstance(bundle, dict)
        and isinstance(evidence, dict)
        and bundle.get("evidence_type") == kind
        and evidence.get("evidence_type") == kind,
        "Input evidence kind does not match explicit adapter mode",
    )
    canonical = sparse.validate_bundle(bundle)
    gate = admission.evaluate(canonical, evidence)
    _need(
        gate["baseline"]["status"] == "VERIFIED", "Missing or mismatched exact frozen dispositions"
    )
    return canonical, gate


def _admitted_pairs(canonical, gate):
    expected, _ = tracking.eligible_pairs(canonical["groups"])
    admitted = {tuple(row) for row in gate["admitted_pairs"]}
    _need(admitted == expected, "Incomplete cohort: Phase 3 and geometry eligible pair sets differ")
    _need(len({key[0] for key in admitted}) >= 2, "No admitted multiwell cohort")
    return admitted


def _admit_locked_documents(
    bundle,
    evidence,
    authorization,
    *,
    mode,
    bundle_hash,
    evidence_hash,
    authorization_hash,
    experimental_affine=False,
):
    """Shared gate for exact bytes already checked by trusted ingress readers."""
    _need(mode in KINDS, "Explicit fixture or authentic mode required")
    _need(type(experimental_affine) is bool, "Experimental affine opt-in must be boolean")
    kind, purpose = KINDS[mode]
    canonical, gate = _evaluate_packet(bundle, evidence, kind)
    sources = _authorize(authorization, canonical, gate, bundle_hash, evidence_hash, purpose)
    admitted = _admitted_pairs(canonical, gate)
    include_affine = mode == "fixture" or experimental_affine
    inputs = {
        "bundle_sha256": bundle_hash,
        "evidence_sha256": evidence_hash,
        "authorization_sha256": authorization_hash,
    }
    return canonical, gate, sources, admitted, authorization, inputs, include_affine


def _source_digest(sources):
    return benchmark._digest(sorted(sources, key=lambda row: tuple(row[f] for f in SOURCE_FIELDS)))


def preflight(
    bundle_path,
    evidence_path,
    authorization_path,
    *,
    mode,
    expected_bundle_sha256,
    expected_evidence_sha256,
    expected_authorization_sha256,
    experimental_affine=False,
):
    """Check the locked packet without matching, opening images or writing output."""
    _, _, sources, admitted, _, inputs, include_affine = _load_admitted(
        bundle_path,
        evidence_path,
        authorization_path,
        mode=mode,
        expected_bundle_sha256=expected_bundle_sha256,
        expected_evidence_sha256=expected_evidence_sha256,
        expected_authorization_sha256=expected_authorization_sha256,
        experimental_affine=experimental_affine,
    )
    return {
        "admission_status": "VERIFIED",
        "mode": mode,
        "evidence_type": KINDS[mode][0],
        "admitted_wells": len({row[0] for row in admitted}),
        "admitted_pairs": len(admitted),
        "inputs": inputs,
        "source_roster_sha256": _source_digest(sources),
        "experimental_affine": include_affine,
        "assurance": "EXACT_METADATA_AND_APPROVAL_HASHES_NOT_SIGNER_OR_PHYSICAL_AUTHENTICATION",
        "tracking": "NOT_RUN",
        "authentic_accuracy": "NOT_EVALUATED",
    }


def run(
    bundle_path,
    evidence_path,
    authorization_path,
    out,
    *,
    mode,
    expected_bundle_sha256,
    expected_evidence_sha256,
    expected_authorization_sha256,
    experimental_affine=False,
):
    """Run exact locked and written-cleared declarations; never follow an image locator."""
    canonical, gate, sources, admitted, authorization, inputs, include_affine = _load_admitted(
        bundle_path,
        evidence_path,
        authorization_path,
        mode=mode,
        expected_bundle_sha256=expected_bundle_sha256,
        expected_evidence_sha256=expected_evidence_sha256,
        expected_authorization_sha256=expected_authorization_sha256,
        experimental_affine=experimental_affine,
    )
    prediction = tracking._evaluate(
        canonical, admitted=admitted, experimental_affine=include_affine
    )
    options = benchmark.options()
    if not include_affine:
        options = {
            **{key: value for key, value in options.items() if key != "affine_rescue"},
            "methods": list(prediction["methods"]),
        }
    totals, agreement = tracking.disposition_summary(prediction["links"], prediction["methods"])
    queue, sample_counts = _review_queue(gate, prediction, sources)
    artifacts = {
        "association_outcomes.json": prediction["links"],
        "visit_ledger.json": gate["visits"],
        "track_hypotheses.json": prediction["graph"],
        "blinded_review_queue.json": queue,
    }
    manifest = {
        "schema_version": ADAPTER_SCHEMA,
        "mode": mode,
        "evidence_type": KINDS[mode][0],
        "authentic_comparison": "EVALUATED_METADATA_AGREEMENT_ONLY"
        if mode == "authentic"
        else "NOT_EVALUATED",
        "frozen_production": "RECORDED_NOT_EXECUTED"
        if mode == "authentic"
        else "FIXTURE_CONTROL_NOT_PRODUCTION",
        "accuracy": "NOT_EVALUATED",
        "reference_labels": "UNAVAILABLE",
        "assurance": "EXACT_METADATA_AND_APPROVAL_HASHES_NOT_SIGNER_OR_PHYSICAL_AUTHENTICATION",
        "authorization": {
            "sha256": inputs["authorization_sha256"],
            "purpose": KINDS[mode][1],
            "receipt_id": authorization["receipt_id"],
        },
        "inputs": {k: inputs[k] for k in ("bundle_sha256", "evidence_sha256")},
        "source_roster_sha256": _source_digest(sources),
        "implementation_sha256": {
            **benchmark.implementation(),
            "src/tmem_align/audit_v1/phase6_admission_adapter.py": benchmark._sha(
                Path(__file__).read_bytes()
            ),
        },
        "options_sha256": benchmark._digest(options),
        "experimental_affine": include_affine,
        "admission": {**gate, "input_lock": "VERIFIED", "authorization_lock": "VERIFIED"},
        "methods": prediction["methods"],
        "method_summary": totals,
        "disagreement_not_accuracy": agreement,
        "review_strata_counts": sample_counts,
        "pair_status_counts": dict(sorted(Counter(r["status"] for r in gate["pairs"]).items())),
        "deterministic_artifact_sha256": {
            name: benchmark._digest(value) for name, value in artifacts.items()
        },
    }
    benchmark._bytes(manifest)
    output = private_output(out, inputs=(bundle_path, evidence_path, authorization_path))
    for name, value in artifacts.items():
        phase5._write(output / name, value)
    phase5._write(output / "adapter_manifest.json", manifest)
    return manifest
