"""Index saved acquisition metadata and screen affected custodian returns."""

from __future__ import annotations

from collections import Counter
import csv
import json
from pathlib import Path

from .delivery import file_record, write_json


KEY = ("cohort", "scope", "well", "visit", "fov", "source_id")
RETURN_SCHEMA = "tmem.custodian_returns.v1"
RETENTION = {"retained", "partially_retained", "retained_unavailable", "never_retained",
             "unknown", "assembled_only"}


def _key(row):
    return tuple(row.get(field) for field in KEY)


def _selector(row):
    return row.get("source_selector") or row.get("source_selection") or None


def _returns(path, rows, counts):
    if path is None:
        return []
    path = Path(path)
    document = json.loads(path.read_text(encoding="utf-8"))
    if document.get("schema") != RETURN_SCHEMA or not isinstance(document.get("records"), list):
        raise ValueError(f"Expected {RETURN_SCHEMA} custodian document")
    by_key = {_key(row): row for row in rows}
    seen = Counter(_key(record) for record in document["records"])
    decisions = []
    for record in document["records"]:
        key = _key(record)
        baseline = by_key.get(key)
        result = {"key": dict(zip(KEY, key)), "record": record,
                  "acceptance": "REFUSED", "baseline_gate_unchanged": True}
        if counts[key] != 1 or seen[key] != 1:
            reason = "Missing or ambiguous baseline/return key"
        elif not baseline.get("source_sha256") or baseline["source_sha256"] != record.get("source_sha256"):
            reason = "Return must match the recorded source SHA-256"
        elif not _selector(baseline) or _selector(baseline) != record.get("source_selector"):
            reason = "Return must match the exact recorded source selector"
        elif baseline.get("source_frame_uid") and baseline["source_frame_uid"] != record.get("source_frame_uid"):
            reason = "Return must match the recorded source-frame UID"
        elif any(not isinstance(record.get(k), str) or not record[k].strip()
                 for k in ("custodian", "version", "returned_at", "authority_record")):
            reason = "Supply custodian provenance, return date, version and authority record"
        elif record.get("retention") not in RETENTION:
            reason = "Supply an explicit retention disposition"
        elif record["retention"] == "assembled_only" and not record.get("footprint"):
            reason = "Stored-only return must record acquired footprint or explicit unknown"
        else:
            result["acceptance"] = "BOUND_AFFECTED_ROW_PENDING_AUTHORITY_AND_GEOMETRY_REVIEW"
            reason = "Binding matches. Confirm custodian authority and run the applicable independent gate."
            result["saved_gates"] = {k: baseline.get(k) for k in ("field_eligibility", "well_eligibility")}
        decisions.append({**result, "reason": reason})
    return decisions


def catalog_rosters(rosters, out, *, returns=None):
    """Preserve source rows and separate their metadata from actual execution."""
    rosters, out = list(map(Path, rosters)), Path(out)
    if not rosters:
        raise ValueError("Provide at least one saved roster")
    rows, source_files = [], []
    for path in rosters:
        before = file_record(path)
        with path.open(newline="", encoding="utf-8-sig") as stream:
            reader = csv.DictReader(stream)
            if not set(KEY) <= set(reader.fieldnames or []) or len(reader.fieldnames) != len(set(reader.fieldnames)):
                raise ValueError(f"Missing or duplicate source identity columns in {path}")
            for row in reader:
                if None in row or None in row.values():
                    raise ValueError(f"Malformed saved record at {path}:{reader.line_num}")
                rows.append(row)
        if file_record(path) != before:
            raise ValueError(f"Roster changed during read: {path}")
        source_files.append({"file": str(path), **before})
    counts = Counter(_key(row) for row in rows)
    reports = []
    for row in rows:
        reasons = []
        if any(not field for field in _key(row)):
            reasons.append("MISSING_SOURCE_KEY")
        if counts[_key(row)] != 1:
            reasons.append("DUPLICATE_SOURCE_KEY")
        reports.append({"record": row, "audit_flags": reasons,
                        "selector": _selector(row),
                        "content_identity": "RECORDED_SHA256" if row.get("source_sha256")
                        else "NO_RECORDED_HASH",
                        "file_name_assignment_only": row.get("inventory_status", "").upper().startswith("FILENAME"),
                        "exact_blocker": row.get("blocker") or row.get("blocker_code") or None})
    groups = {}
    for k in ("scope", "input_type", "inventory_status", "field_eligibility", "well_eligibility",
              "field_execution", "well_execution", "preflight_status", "independent_validation"):
        groups[k] = dict(Counter(row.get(k) or "UNASSIGNED" for row in rows))
    return_pin = file_record(returns) if returns else None
    changes = _returns(returns, rows, counts)
    if returns and file_record(returns) != return_pin:
        raise ValueError("Custodian return changed during read")
    report = {"schema": "tmem.saved_acquisition_catalog.v1", "record_count": len(rows),
              "input_rosters": source_files, "summary": groups, "records": reports,
              "affected_returns": changes, "return_document": return_pin,
              "input_pixels_decoded": False, "scientific_roster_changed": False}
    out.mkdir(exist_ok=False)
    write_json(out / "CATALOG.json", report)
    return report
