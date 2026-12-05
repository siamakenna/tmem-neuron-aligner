"""Join exact PR15 field receipts with independently supplied 488 admission records."""

import json
import os
import re
import stat
from pathlib import PurePosixPath

from ..source_context import PACKAGE, frozen_source_bytes, source_root
from . import cohort_admission as admission
from . import phase6_admission_adapter as adapter
from . import sparse_tracking_benchmark as sparse
from .full_plate import REPO, plain

CONFIG = "tmem.registered_admission_export.v1"
LINEAGE = "tmem.registered_admission_lineage.v1"
DETECTIONS = "tmem.registered_488_detection_roster.v1"
REQUEST = "tmem.registered_admission_clearance_request.v1"
PR15 = "tmem.full_dataset.v2"
INPUTS = ("manifest", "lineage", "detections", "production")
RECEIPTS = ("completed", "qc", "remaps")
CHANNELS = ["405", "561", "488"]
NON_AUTH_CHECKS = admission.CHECKS[:-1]
AUTH_CHECK = admission.CHECKS[-1]
KIND, PURPOSE = adapter.KINDS["authentic"]
SCOPE = ("well", "site_or_scope")
QC_FILE = "REGISTRATION_QC_PRIVATE.json"
REMAPS_FILE = "CHANNEL_REMAPS_PRIVATE.json"
ENGINE_FILES = ("full_dataset.py", "project_adapter.py")
PROJECT_FILES = (
    "scripts/run_260213_longitudinal_pilot.py",
    "src/tmem_align/register.py",
    "src/tmem_align/registration_qc.py",
    "src/tmem_align/preprocess.py",
    "src/tmem_align/audit_v1/plate_preflight.py",
)

_exact = admission._exact
_key = admission._key


class ExportError(ValueError):
    """A public-safe validation message containing no private input values."""


def _need(condition, reason):
    if not condition:
        raise ExportError(reason)


def _json_bytes(path, *, expected=None, cap=sparse.CAP_BYTES):
    """Read and optionally lock exactly one JSON metadata file, keeping its bytes."""
    path = plain(path)
    _need(path.suffix == ".json", "Require an explicit .json metadata input")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
        info = os.fstat(stream.fileno())
        _need(
            stat.S_ISREG(info.st_mode) and info.st_size <= cap, "Require bounded regular metadata"
        )
        payload = stream.read(cap + 1)
    _need(len(payload) <= cap, "Metadata exceeds byte cap")
    if expected is not None:
        _need(sparse._sha(payload) == expected, "Input SHA-256 mismatch")

    def finite(value):
        number = float(value)
        _need(sparse._number(number), "Nonfinite metadata number")
        return number

    doc = json.loads(
        payload.decode("utf-8-sig"),
        object_pairs_hook=sparse._unique_object,
        parse_constant=sparse._invalid_constant,
        parse_float=finite,
    )
    return path, payload, doc


def _locked_path(record, parent):
    _exact(record, ("path", "sha256"), "locked input")
    value, digest = record["path"], record["sha256"]
    _need(
        admission._known(value)
        and not value.startswith(("~", "//"))
        and not any(char in value for char in "\\*?[]")
        and re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", value) is None
        and sparse._digest(digest),
        "Require explicit local metadata path and expected SHA-256",
    )
    return plain(parent / value), digest


def _read_config(path):
    path, _, profile = _json_bytes(path, cap=64 * 1024)
    _exact(profile, ("schema_version", *INPUTS, "tasks"), "export profile")
    _need(profile["schema_version"] == CONFIG, "Unsupported export profile")
    tasks = profile["tasks"]
    _need(isinstance(tasks, list) and 0 < len(tasks) <= sparse.MAX_GROUPS, "Invalid task count")
    files = [path]

    def read(record):
        target, digest = _locked_path(record, path.parent)
        source, _, document = _json_bytes(target, expected=digest)
        files.append(source)
        return document, digest

    metadata = {name: read(profile[name]) for name in INPUTS}
    documents = {name: metadata[name][0] for name in INPUTS}
    receipt_docs = {}
    for entry in tasks:
        _exact(entry, ("task_id", *RECEIPTS), "task receipt locks")
        task_id = entry["task_id"]
        _need(
            isinstance(task_id, str)
            and re.fullmatch(r"[A-Z][0-9]{2}__[A-Za-z0-9_-]{1,50}", task_id)
            and task_id not in receipt_docs,
            "Invalid or duplicate task ID",
        )
        receipt_docs[task_id] = {name: read(entry[name]) for name in RECEIPTS}
    locks = {name: metadata[name][1] for name in INPUTS}
    return documents, receipt_docs, files, locks


def _object_sha(value):
    return sparse._sha(sparse._canonical(value))


def _receipt_artifact(record, digest):
    return (
        isinstance(record, dict)
        and set(record) == {"bytes", "sha256"}
        and type(record["bytes"]) is int
        and record["bytes"] > 0
        and sparse._digest(digest)
        and record["sha256"] == digest
    )


def _manifest_tasks(manifest, requested):
    _need(manifest["schema"] == PR15, "Unsupported acquisition manifest")
    manifest_hash = manifest["manifest_sha256"]
    _need(
        manifest_hash == _object_sha({k: v for k, v in manifest.items() if k != "manifest_sha256"}),
        "Acquisition manifest semantic SHA mismatch",
    )
    for field in ("raw_root", "out_root"):
        _need(
            admission._known(manifest[field])
            and PurePosixPath(manifest[field]).is_absolute()
            and str(PurePosixPath(manifest[field])) == manifest[field]
            and ".." not in PurePosixPath(manifest[field]).parts,
            "Invalid acquisition storage locator",
        )
    profile = manifest["profile"]
    days = profile["days"]
    storage = profile["processing"].get("array_storage", "npy")
    _need(
        profile["name"] == "february_neuron"
        and manifest["planned_modality"] == "fluorescence"
        and profile.get("modality", "fluorescence") == "fluorescence"
        and profile["channels"] == CHANNELS
        and profile["identity_channel"] == "488"
        and profile["processing"].get("downstream", "neuron") == "neuron"
        and storage in ("npy", "npy.gz")
        and isinstance(days, list)
        and days
        and all(type(day) is int and day in sparse.DAYS for day in days)
        and days == sorted(set(days))
        and (days == list(sparse.DAYS) or manifest["subset_requested"] is True),
        "Require supported 488 fluorescence acquisition and recorded visit scope",
    )
    source = manifest["source"]
    for name in ENGINE_FILES:
        _need(
            source["engine_files"].get(name)
            == sparse._sha(frozen_source_bytes(f"tools/full_dataset_v2/{name}")),
            "Acquisition engine fingerprint is not the supported writer",
        )
    for name in PROJECT_FILES:
        _need(
            source["project_files"].get(name) == sparse._sha(frozen_source_bytes(name)),
            "Acquisition registration/preprocessing source fingerprint mismatch",
        )
    selected, ids, scopes = {}, set(), set()
    for task in manifest["tasks"]:
        task_id = task["id"]
        _need(isinstance(task_id, str) and task_id not in ids, "Duplicate/invalid manifest task ID")
        ids.add(task_id)
        if task_id not in requested:
            continue
        scope = task["well"], task["site"]
        _need(
            scope not in scopes and task_id == "__".join(scope) and task["scope"] == "field_series",
            "Require unique authenticated physical field series (no mosaics)",
        )
        _need("geometry_evidence" not in task, "Mosaic geometry is not supported for field series")
        scopes.add(scope)
        selected[task_id] = task
    _need(set(selected) == set(requested), "Requested acquisition task missing from manifest")
    return selected, days, storage


def _by_day(records, field, days):
    _need(
        isinstance(records, list)
        and len(records) == len(days)
        and all(type(row[field]) is int for row in records),
        "Incomplete, duplicate or invalid visit receipt rows",
    )
    result = {row[field]: row for row in records}
    _need(set(result) == set(days), "Receipt does not cover exact acquisition visit roster")
    return result


def _supported_receipts(manifest, task, supplied, days):
    completed, _ = supplied["completed"]
    qc, qc_sha = supplied["qc"]
    remaps, remaps_sha = supplied["remaps"]
    manifest_hash = manifest["manifest_sha256"]
    _need(
        completed["schema"] == PR15
        and completed["status"] == "completed"
        and completed["id"] == task["id"]
        and completed["manifest_sha256"] == manifest_hash
        and completed["binding"]
        == _object_sha({"manifest": manifest_hash, "task": task, "inputs": completed["inputs"]})
        and completed["result"]["scope"] == "field_series"
        and completed["result"]["days"] == days,
        "Completed task does not bind the exact acquisition manifest and inputs",
    )
    outputs = completed["outputs"]
    _need(
        _receipt_artifact(outputs.get(QC_FILE), qc_sha)
        and _receipt_artifact(outputs.get(REMAPS_FILE), remaps_sha),
        "Registration QC or channel remap bytes are not bound to completion",
    )
    return (
        _by_day(task["observations"], "day", days),
        _by_day(qc["visits"], "timepoint_day", days),
        _by_day(remaps, "day", days),
        completed,
    )


def _indexed_selector(c, position="NA", time="NA", z="NA"):
    return f"series=NA;scene=NA;position={position};t={time};z={z};c={c}"


def _check_calibration(observation, inputs):
    """Check the writer's declarations against receipts, without touching field bytes."""
    calibration = observation.get("calibration", {})
    _need(
        isinstance(calibration, dict) and set(calibration) <= {"flatfield", "darkfield"},
        "Unsupported acquisition calibration role",
    )
    for declaration in calibration.values():
        _need(
            isinstance(declaration, dict)
            and set(declaration) == {"path", "sha256", "channels", "provenance"}
            and admission._known(declaration["path"])
            and sparse._digest(declaration["sha256"])
            and declaration["channels"] == CHANNELS
            and admission._known(declaration["provenance"]),
            "Calibration requires an exact locator, hash, provenance and canonical channel order",
        )
        locator = declaration["path"]
        opaque = PurePosixPath(locator)
        _need(
            opaque.anchor == "/"
            and len(opaque.parts) > 1
            and ".." not in opaque.parts
            and str(opaque) == locator,
            "Calibration requires an absolute canonical recorded locator",
        )
        record = inputs.get(locator)
        _need(
            isinstance(record, dict)
            and set(record) == {"bytes", "mtime_ns", "inode", "sha256"}
            and all(type(record[key]) is int for key in ("bytes", "mtime_ns", "inode"))
            and record["bytes"] > 0
            and record["inode"] >= 0
            and record["sha256"] == declaration["sha256"],
            "Calibration is missing its exact completed input receipt",
        )


def _check_frame(manifest, task, scope, frame, original, registered, receipt, storage):
    day = frame["day"]
    observation, qc, remap, completed = receipt
    obs, qc, remap = observation[day], qc[day], remap[day]
    header, sizes = obs["header"], obs["header"]["sizes"]
    locator, site_evidence = obs["path"], obs["evidence"]
    inputs = completed["inputs"]
    _check_calibration(obs, inputs)
    raw, physical = inputs[locator], inputs[site_evidence["path"]]
    _need(
        (obs["well"], obs["site"]) == scope
        and (header["well"], header["day"], header["path"]) == (scope[0], day, locator)
        and header["modality"] == "fluorescence"
        and header["error"] is None
        and header["is_rgb"] is False
        and original.get("path") == locator
        and original["sha256"] == raw["sha256"]
        and all(
            type(raw[key]) is int and raw[key] == header["stat"][key]
            for key in ("bytes", "mtime_ns", "inode")
        )
        and sparse._digest(site_evidence["sha256"])
        and physical["sha256"] == site_evidence["sha256"]
        and admission._known(site_evidence["reason"]),
        "Original acquisition, physical site evidence or input SHA mismatch",
    )
    channels, channel_map = header["channels"], obs["channel_map"]
    _need(
        set(sizes) <= set("PTZCYX")
        and all(type(length) is int and length > 0 for length in sizes.values())
        and sizes.get("T", 1) == sizes.get("Z", 1) == 1
        and sizes.get("C", 1) == len(CHANNELS)
        and len(channels) == len(CHANNELS)
        and set(channels) == set(channel_map.values())
        and set(channel_map) == set(CHANNELS),
        "Unsupported acquisition axes or undeclared channel labels",
    )
    indices = {}
    for dim, key in zip("PTZ", ("position", "time", "z"), strict=True):
        index = obs[key]
        _need(type(index) is int and 0 <= index < sizes.get(dim, 1), "Invalid detector index")
        indices[dim] = index
    order = [channels.index(channel_map[role]) for role in CHANNELS]
    _need(
        remap["site"] == scope[1]
        and remap["canonical_channels"] == CHANNELS
        and remap["source_channel_names"] == channels
        and remap["canonical_to_source_indices"] == order
        and remap["selection"] == indices
        and remap["pixel_interpretation"]
        == "no projection, no rescale, exact selected detector pixels"
        and original.get("selector")
        == _indexed_selector(order[2], *(indices[d] if d in sizes else "NA" for d in "PTZ")),
        "Exact indexed 488 selector or acquisition remap mismatch",
    )
    artifact = f"day{day:02d}_registered.{storage}"
    output = PurePosixPath(manifest["out_root"], task["id"], "artifacts", artifact)
    _need(
        registered.get("path") == str(output)
        and registered.get("selector") == _indexed_selector(2)
        and _receipt_artifact(completed["outputs"].get(artifact), registered["sha256"])
        and original["shape_yx"] == registered["shape_yx"] == [sizes["Y"], sizes["X"]],
        "Registered 488 locator, selector, shape or output digest mismatch",
    )
    dy, dx = qc["estimated_y_shift"], qc["estimated_x_shift"]
    visit_pass, well_pass = qc["qc_pass"], qc.get("well_registration_qc_pass", True)
    _need(
        qc["well"] == scope[0]
        and qc["registration_channel"] == "488"
        and type(visit_pass) is bool
        and type(well_pass) is bool
        and frame["registration_qc"] == ("pass" if visit_pass and well_pass else "fail")
        and sparse._number(dx)
        and sparse._number(dy)
        and frame["transform"]["matrix"] == [[1, 0, dx], [0, 1, dy], [0, 0, 1]],
        "Recorded 488 transform or registration QC mismatch",
    )


def _visit_records(rows, what):
    _need(
        isinstance(rows, list) and len(rows) <= sparse.MAX_GROUPS * len(sparse.DAYS),
        f"Invalid {what} row count",
    )
    result = {}
    for row in rows:
        key = _key(row)
        _need(
            all(admission._known(value) for value in key[:2])
            and type(key[2]) is int
            and key[2] in sparse.DAYS
            and key not in result,
            f"Duplicate or invalid {what} visit key",
        )
        result[key] = row
    return result


def _drafts(documents, requested):
    manifest, lineage, detections, production = (documents[name] for name in INPUTS)
    tasks, days, storage = _manifest_tasks(manifest, requested)
    receipts = {
        (task["well"], task["site"]): (
            task,
            _supported_receipts(manifest, task, requested[i], days),
        )
        for i, task in tasks.items()
    }
    _exact(
        lineage,
        (
            "schema_version",
            "provenance",
            "selection",
            "sources",
            "groups",
            "experiment_id",
            "plate_id",
            "clearance_receipt_id",
            "visits",
        ),
        "lineage sidecar",
    )
    _exact(detections, ("schema_version", "visits"), "detection sidecar")
    _need(
        lineage["schema_version"] == LINEAGE
        and detections["schema_version"] == DETECTIONS
        and lineage["provenance"]["config_sha256"] == _object_sha(manifest["profile"])
        and adapter._custody_reference(lineage["clearance_receipt_id"]),
        "Require matching acquisition config and externally reserved clearance receipt",
    )
    attested, rosters = (
        _visit_records(doc["visits"], kind)
        for doc, kind in ((lineage, "lineage"), (detections, "detection-roster"))
    )
    groups = lineage["groups"]
    _need(isinstance(groups, list) and len(groups) == len(receipts), "Lineage scope mismatch")
    seen, detection_digests = set(), {}
    for group in groups:
        scope = tuple(group[field] for field in SCOPE)
        _need(
            scope in receipts and scope not in seen and group["site_kind"] == "physical-site",
            "Lineage does not match authenticated physical field tasks",
        )
        seen.add(scope)
        frames = _by_day(group["frames"], "day", sparse.DAYS)
        for day, frame in frames.items():
            observed = day in days
            _need(
                "detections" not in frame
                and frame["status"] == ("observed" if observed else "missing"),
                "Every scheduled visit must explicitly preserve its acquisition disposition",
            )
            frame["detections"] = []
            if not observed:
                _need(
                    frame["registration_qc"] != "pass", "Missing visit cannot pass registration QC"
                )
                continue
            key = (*scope, day)
            _need(
                key in attested and key in rosters,
                "Missing exact observed visit or detection roster",
            )
            visit, roster = attested[key], rosters.pop(key)
            _exact(visit, (*SCOPE, "day", "acquisition_id", "checks"), "observed lineage visit")
            _exact(
                roster,
                (
                    *SCOPE,
                    "day",
                    "registered_source_id",
                    "registered_frame_id",
                    "registered_sha256",
                    "complete",
                    "receipt_ref",
                    "detections",
                ),
                "488 detection roster",
            )
            checks = visit["checks"]
            _need(
                set(checks) == set(NON_AUTH_CHECKS)
                and all(check["status"] == "VERIFIED" for check in checks.values())
                and roster["complete"] is True
                and roster["receipt_ref"] == checks["detection_roster"]["receipt_ref"]
                and roster["registered_source_id"] == frame["registered_source_id"]
                and roster["registered_frame_id"] == frame["registered_frame_id"],
                "Missing independent visit checks or complete bound 488 detection roster",
            )
            frame["detections"] = roster["detections"]
            checks[AUTH_CHECK] = {
                "status": "VERIFIED",
                "receipt_ref": lineage["clearance_receipt_id"],
            }
            # The hypothetical authorization reference above is serialized in memory only.
            # The actual file is emitted only after exact external written approval passes.
            detection_digests[key] = roster["registered_sha256"]
    _need(not rosters and set(attested) == set(detection_digests), "Surplus visit/roster")
    bundle = sparse.validate_bundle(
        {
            "schema_version": sparse.SCHEMA,
            "evidence_type": KIND,
            **{name: lineage[name] for name in ("provenance", "selection", "sources", "groups")},
            "baseline": production,
        }
    )
    sources = {sparse._source_key(row): row for row in bundle["sources"]}
    for group in bundle["groups"]:
        scope = sparse._group_key(group)
        task, receipt = receipts[scope]
        for frame in group["frames"]:
            if frame["status"] != "observed":
                continue
            original = admission._source(sources, frame, "original")
            registered = admission._source(sources, frame, "registered")
            roster_sha = detection_digests[(*scope, frame["day"])]
            _need(registered["sha256"] == roster_sha, "Detection roster registered SHA mismatch")
            _check_frame(manifest, task, scope, frame, original, registered, receipt, storage)
    evidence = {
        "schema_version": admission.EVIDENCE_SCHEMA,
        "evidence_type": KIND,
        "experiment_id": lineage["experiment_id"],
        "plate_id": lineage["plate_id"],
        "population_sha256": sparse.population_digest(bundle),
        "visits": [attested[key] for key in sorted(attested)],
    }
    canonical, gate = adapter._evaluate_packet(bundle, evidence, KIND)
    adapter._admitted_pairs(canonical, gate)
    scope_sources = adapter._source_rows(canonical, gate["visits"])
    bundle_payload, evidence_payload = map(_render, (bundle, evidence))
    request = {
        "schema_version": REQUEST,
        "decision": "NOT_AUTHORIZED",
        "purpose": PURPOSE,
        "evidence_type": KIND,
        "receipt_id": lineage["clearance_receipt_id"],
        "experiment_id": evidence["experiment_id"],
        "plate_id": evidence["plate_id"],
        "bundle_sha256": sparse._sha(bundle_payload),
        "evidence_sha256": sparse._sha(evidence_payload),
        "sources": sorted(
            scope_sources, key=lambda row: tuple(row[f] for f in adapter.SOURCE_FIELDS)
        ),
    }
    return bundle, evidence, bundle_payload, evidence_payload, request


def _render(document):
    payload = sparse._canonical(document) + b"\n"
    _need(len(payload) <= sparse.CAP_BYTES, "Rendered packet exceeds metadata cap")
    return payload


def _upstream_locks(metadata_locks, tasks):
    return {
        "acquisition_metadata_sha256": metadata_locks,
        "task_receipt_sha256": {
            task_id: {role: receipts[role][1] for role in RECEIPTS}
            for task_id, receipts in tasks.items()
        },
    }


def _new_output(out, inputs, manifest):
    out = plain(out)
    protected = [REPO, PACKAGE, source_root(), *inputs]
    for path in protected:
        _need(not (out.is_relative_to(path) or path.is_relative_to(out)), "Unsafe output location")
    protected_stats = [path.lstat() for path in protected]
    for base in (manifest["raw_root"], manifest["out_root"]):
        a, b = PurePosixPath(str(out).casefold()), PurePosixPath(base.casefold())
        _need(not (a.is_relative_to(b) or b.is_relative_to(a)), "Unsafe acquisition storage output")
    for ancestor in out.parents:
        info = ancestor.lstat()
        _need(
            stat.S_ISDIR(info.st_mode)
            and not any(os.path.samestat(info, rhs) for rhs in protected_stats),
            "Unsafe output ancestor",
        )
    out.mkdir(exist_ok=False, mode=0o700)
    return out


def _write(out, name, payload):
    with os.fdopen(
        os.open(out / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb"
    ) as stream:
        stream.write(payload)


def prepare(config, out):
    """Write a request only. Never emit the packet or an approval."""
    documents, tasks, inputs, metadata_locks = _read_config(config)
    *_, request = _drafts(documents, tasks)
    request.update(_upstream_locks(metadata_locks, tasks))
    payload = _render(request)
    target = _new_output(out, inputs, documents["manifest"])
    _write(target, "clearance-request.json", payload)
    return request


def export(config, clearance_path, out, *, expected_clearance_sha256):
    """Export the exact packet only after independently supplied clearance passes."""
    _need(sparse._digest(expected_clearance_sha256), "Require independent clearance SHA-256")
    documents, tasks, inputs, metadata_locks = _read_config(config)
    source, approval_payload, approval = _json_bytes(
        clearance_path, expected=expected_clearance_sha256
    )
    bundle, evidence, bundle_payload, evidence_payload, request = _drafts(documents, tasks)
    _, _, _, _, _, locks, _ = adapter._admit_locked_documents(
        bundle,
        evidence,
        approval,
        mode="authentic",
        bundle_hash=request["bundle_sha256"],
        evidence_hash=request["evidence_sha256"],
        authorization_hash=expected_clearance_sha256,
    )
    roles = {
        "bundle": ("bundle.json", bundle_payload),
        "evidence": ("admission-evidence.json", evidence_payload),
        "authorization": ("written-clearance.json", approval_payload),
    }
    profile = {
        "schema_version": "tmem.researcher_workflow.v1",
        **{
            role: {"path": name, "sha256": locks[f"{role}_sha256"]}
            for role, (name, _) in roles.items()
        },
    }
    completion = {
        "schema_version": "tmem.registered_admission_export_completion.v1",
        "inputs": locks,
        **_upstream_locks(metadata_locks, tasks),
        "status": "EXACT_PACKET_ADMITTED",
        "assurance": "METADATA_BINDINGS_ONLY_NOT_SIGNER_OR_PHYSICAL_AUTHENTICATION",
        "tracking": "NOT_RUN",
        "authentic_accuracy": "NOT_EVALUATED",
    }
    target = _new_output(out, [*inputs, source], documents["manifest"])
    for name, payload in roles.values():
        _write(target, name, payload)
    _write(target, "researcher-workflow.json", _render(profile))
    _write(target, "completion.json", _render(completion))
    return completion
