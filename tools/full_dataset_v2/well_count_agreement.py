#!/usr/bin/env python3
"""Compare well counts over explicitly reviewed, matching measurement coverage.

The manifest supplies the evidence for equivalent footprints and aggregation. The
input hashes bind that decision to the tables; the program does not infer image
geometry, count accuracy, or biological outcomes.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
from statistics import mean


SCHEMA = "tmem.well_count_agreement.v1"
AGGREGATION_RULES = {"sum_nonoverlapping_fields", "one_assembled_region"}
OBSERVED = {"observed", "observed_empty"}
UNOBSERVED = {"missing", "failed", "excluded"}
DIGEST = re.compile(r"[0-9a-f]{64}")
INTEGER = re.compile(r"[0-9]+")
SCOPE_COLUMNS = ("footprint_sha256", "object_rule", "edge_rule")
COUNT_COLUMNS = ("well", "slot", "status", "count", *SCOPE_COLUMNS)
LEDGER_COLUMNS = (
    "well", "slot", "experimental_unit", "status", "exclusion_reasons", "aggregation_rule",
    "expected_fields", "observed_pipeline_fields", "reported_count", "pipeline_count",
    "paired_mean_count", "signed_difference", "absolute_difference", "scope_review_ref",
)
UNIT_COLUMNS = (
    "experimental_unit", "reviewed_well_slots", "matched_well_slots", "excluded_well_slots",
    "mean_signed_difference", "mean_absolute_difference",
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def locked(path, expected, label):
    require(isinstance(expected, str) and DIGEST.fullmatch(expected), f"Invalid {label} SHA-256.")
    require(path.is_file(), f"The {label} input must be a regular file.")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == expected, f"{label} SHA-256 mismatch.")
    return raw


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "Repeated manifest key.")
        result[key] = value
    return result


def reject_constant(_value):
    raise ValueError("Non-finite manifest value.")


def token(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def footprint(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def load_plan(raw):
    plan = json.loads(raw, object_pairs_hook=unique_keys, parse_constant=reject_constant)
    require(isinstance(plan, dict) and plan.get("schema") == SCHEMA,
            "Expected a versioned, reviewed well-count manifest.")
    inputs = plan.get("inputs")
    require(isinstance(inputs, dict) and set(inputs) == {"reported", "pipeline"},
            "Manifest needs reported and pipeline input bindings.")
    wells = plan.get("wells")
    require(isinstance(wells, list) and wells, "Manifest needs at least one reviewed well and slot.")
    scopes = {}
    for scope in wells:
        required = ("well", "slot", "experimental_unit", "scope_review_ref", "object_rule", "edge_rule",
                    "aggregation_rule")
        require(isinstance(scope, dict) and all(token(scope.get(name)) for name in required)
                and footprint(scope.get("reported_footprint_sha256")),
                "Incomplete reviewed well, slot, rule, or footprint.")
        key = scope["well"], scope["slot"]
        require(key not in scopes, "Repeated reviewed well and slot.")
        require(scope["aggregation_rule"] in AGGREGATION_RULES, "Unknown aggregation rule.")
        fields = scope.get("fields")
        require(isinstance(fields, list) and fields and all(
            isinstance(field, dict)
            and token(field.get("field_id"))
            and footprint(field.get("footprint_sha256")) for field in fields
        ), "Each reviewed scope needs a nonempty list of field and footprint bindings.")
        binding = {field["field_id"]: field["footprint_sha256"] for field in fields}
        require(len(binding) == len(fields), "Repeated field in a reviewed well and slot.")
        require(len(set(binding.values())) == len(fields),
                "Repeated constituent footprint in a reviewed well and slot.")
        if scope["aggregation_rule"] == "one_assembled_region":
            require(len(fields) == 1
                    and fields[0]["footprint_sha256"] == scope["reported_footprint_sha256"],
                    "An assembled region needs one identical reported and pipeline footprint.")
        scopes[key] = scope, binding
    return inputs, scopes


def read_input(folder, spec, label):
    require(isinstance(spec, dict) and token(spec.get("path")), f"Missing {label} input path.")
    relative = Path(spec["path"])
    require(not relative.is_absolute() and ".." not in relative.parts,
            f"Use a relative {label} input within the manifest directory.")
    path = (folder / relative).resolve(strict=True)
    require(path.is_relative_to(folder) and path.is_file(),
            f"The {label} input must be a regular file within the manifest directory.")
    return locked(path, spec.get("sha256"), label)


def read_counts(raw, pipeline):
    stream = io.StringIO(raw.decode("utf-8-sig"), newline="")
    reader = csv.DictReader(stream, strict=True)
    headers = reader.fieldnames or []
    required = set(COUNT_COLUMNS) | ({"field_id"} if pipeline else set())
    require(len(headers) == len(set(headers)) and required.issubset(headers),
            "Count CSV headers are missing or repeated.")
    key_columns = ("well", "slot", "field_id") if pipeline else ("well", "slot")
    groups = defaultdict(list)
    for number, row in enumerate(reader, 2):
        require(None not in row and None not in row.values(),
                f"Malformed count CSV record {number}.")
        require(all(token(row[name]) for name in key_columns),
                f"Missing count key in record {number}.")
        status, count = row["status"], row["count"]
        require(status in OBSERVED | UNOBSERVED, f"Invalid count status in record {number}.")
        if status in OBSERVED:
            require(INTEGER.fullmatch(count)
                    and (int(count) > 0) == (status == "observed"),
                    f"Observed count conflicts with status in record {number}.")
            require(all(token(row[name]) for name in SCOPE_COLUMNS)
                    and footprint(row["footprint_sha256"]),
                    f"Observed count lacks its footprint or counting rules in record {number}.")
        else:
            require(count == "", f"Unobserved count must be blank in record {number}.")
        groups[row["well"], row["slot"]].append(row)
    return groups


def check_reported(rows, scope):
    if len(rows) != 1:
        return None, ["reported_missing" if not rows else "reported_duplicate"]
    row = rows[0]
    if row["status"] not in OBSERVED:
        return None, [f"reported_{row['status']}"]
    reasons = []
    if row["footprint_sha256"] != scope["reported_footprint_sha256"]:
        reasons.append("reported_footprint_mismatch")
    if any(row[name] != scope[name] for name in ("object_rule", "edge_rule")):
        reasons.append("reported_rule_mismatch")
    return None if reasons else int(row["count"]), reasons


def check_pipeline(rows, scope, expected):
    membership = Counter(row["field_id"] for row in rows)
    received = set(membership)
    planned = set(expected)
    reasons = []
    if planned - received:
        reasons.append("pipeline_fields_missing")
    if received - planned:
        reasons.append("pipeline_fields_unexpected")
    if any(count != 1 for count in membership.values()):
        reasons.append("pipeline_fields_duplicate")

    observed = set()
    counts = []
    for row in rows:
        field = row["field_id"]
        if field not in expected:
            continue
        if row["status"] not in OBSERVED:
            reasons.append(f"pipeline_field_{row['status']}")
            continue
        observed.add(field)
        if row["footprint_sha256"] != expected[field]:
            reasons.append("pipeline_footprint_mismatch")
        if any(row[name] != scope[name] for name in ("object_rule", "edge_rule")):
            reasons.append("pipeline_rule_mismatch")
        counts.append(int(row["count"]))
    return None if reasons else sum(counts), len(observed), sorted(set(reasons))


def compare(scopes, reported, pipeline):
    ledger = []
    for key in sorted(scopes.keys() | reported.keys() | pipeline.keys()):
        item = {"well": key[0], "slot": key[1], "status": "excluded"}
        if key not in scopes:
            item["exclusion_reasons"] = "scope_not_reviewed"
            ledger.append(item)
            continue

        scope, fields = scopes[key]
        reported_count, reported_reasons = check_reported(reported.get(key, []), scope)
        pipeline_count, observed, pipeline_reasons = check_pipeline(
            pipeline.get(key, []), scope, fields,
        )
        reasons = reported_reasons + pipeline_reasons
        item.update(
            experimental_unit=scope["experimental_unit"],
            scope_review_ref=scope["scope_review_ref"],
            aggregation_rule=scope["aggregation_rule"], expected_fields=len(fields),
            observed_pipeline_fields=observed,
            reported_count=reported_count, pipeline_count=pipeline_count,
            exclusion_reasons="|".join(reasons),
        )
        if not reasons:
            delta = pipeline_count - reported_count
            item.update(status="matched", paired_mean_count=mean((pipeline_count, reported_count)),
                        signed_difference=delta, absolute_difference=abs(delta))
        ledger.append(item)
    return ledger


def mean_difference(rows, field):
    return mean(row[field] for row in rows) if rows else None


def summarize_units(ledger):
    reviewed_units = defaultdict(list)
    for row in ledger:
        if "experimental_unit" in row:
            reviewed_units[row["experimental_unit"]].append(row)

    units = []
    for name, rows in sorted(reviewed_units.items()):
        matched = [row for row in rows if row["status"] == "matched"]
        units.append({
            "experimental_unit": name,
            "reviewed_well_slots": len(rows),
            "matched_well_slots": len(matched),
            "excluded_well_slots": len(rows) - len(matched),
            "mean_signed_difference": mean_difference(matched, "signed_difference"),
            "mean_absolute_difference": mean_difference(matched, "absolute_difference"),
        })
    return units


def summarize(ledger, units, reviewed, manifest_sha256, inputs):
    matched = [row for row in ledger if row["status"] == "matched"]
    excluded = [row for row in ledger if row["status"] == "excluded"]
    matched_units = [unit for unit in units if unit["matched_well_slots"]]
    reasons = Counter(reason for row in excluded for reason in row["exclusion_reasons"].split("|"))
    return {
        "scope": "descriptive matched-footprint well count agreement",
        "reviewed_well_slots": reviewed,
        "well_slots": len(ledger),
        "matched": len(matched),
        "excluded": len(excluded),
        "reviewed_experimental_units": len(units),
        "matched_experimental_units": len(matched_units),
        "exclusion_reasons": dict(sorted(reasons.items())),
        "mean_signed_difference": mean_difference(matched, "signed_difference"),
        "mean_absolute_difference": mean_difference(matched, "absolute_difference"),
        "mean_signed_difference_equal_unit_weight": mean_difference(matched_units, "mean_signed_difference"),
        "mean_absolute_difference_equal_unit_weight": mean_difference(matched_units, "mean_absolute_difference"),
        "difference_definition": "pipeline minus reported",
        "accuracy_against_independent_reference": None,
        "manifest_sha256": manifest_sha256,
        "input_sha256": {name: inputs[name]["sha256"] for name in ("reported", "pipeline")},
    }


def csv_bytes(columns, rows):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=columns)
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode()


def write_results(output, ledger, units, summary):
    tables = {
        "pair_ledger.csv": csv_bytes(LEDGER_COLUMNS, ledger),
        "experimental_unit_ledger.csv": csv_bytes(UNIT_COLUMNS, units),
    }
    summary["output_sha256"] = {name: hashlib.sha256(data).hexdigest() for name, data in tables.items()}
    summary_bytes = (json.dumps(summary, allow_nan=False, indent=2) + "\n").encode()
    output.mkdir(mode=0o700)
    for name, data in tables.items():
        with (output / name).open("xb") as stream:
            stream.write(data)
    # Write the summary last so that an interrupted run has no completion record.
    with (output / "summary.json").open("xb") as receipt:
        receipt.write(summary_bytes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        manifest = args.manifest.resolve(strict=True)
        inputs, scopes = load_plan(locked(manifest, args.manifest_sha256, "manifest"))
        reported_raw = read_input(manifest.parent, inputs["reported"], "reported")
        pipeline_raw = read_input(manifest.parent, inputs["pipeline"], "pipeline")
        reported = read_counts(reported_raw, pipeline=False)
        pipeline = read_counts(pipeline_raw, pipeline=True)
        ledger = compare(scopes, reported, pipeline)
        units = summarize_units(ledger)
        summary = summarize(ledger, units, len(scopes), args.manifest_sha256, inputs)
        write_results(args.output, ledger, units, summary)
    except (OSError, ValueError, csv.Error, OverflowError) as exc:
        parser.exit(2, f"Well-count agreement stopped: {exc}\n")
    print("Private well-count comparison written.")


if __name__ == "__main__":
    main()
