"""Use invented PR15-shaped declarations only, never lab data or real approvals."""

import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from test_native_roster import plane_lock, roster_request
from test_phase6_admission_adapter import (
    AUTH,
    NO_IMAGE,
    RECEIPT,
    forbid_source_access,
    forbidden_match,
    packet,
    scope,
)

from tmem_align.audit_v1 import phase6_benchmark as fixture_generator
from tmem_align.audit_v1 import phase6_tracking as tracking
from tmem_align.audit_v1 import registered_admission_export as exporter
from tmem_align.audit_v1 import sparse_tracking_benchmark as sparse
from tmem_align.native import roster

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "scripts/export_registered_admission.py"
WORKFLOW_CLI = ROOT / "scripts/researcher_workflow.py"
PR15 = "tmem.full_dataset.v2"
QC = "REGISTRATION_QC_PRIVATE.json"
REMAP = "CHANNEL_REMAPS_PRIVATE.json"
OUT_ROOT = NO_IMAGE + "writer-output"
RAW_ROOT = NO_IMAGE + "detector-input"
DAYS = list(sparse.DAYS)
SKIPPED_DAY = DAYS[4]
CHANNELS = ["405", "561", "488"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def object_sha(record):
    return sha(json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())


def save(path, value):
    path.write_text(json.dumps(value, allow_nan=True), encoding="utf-8")
    return path


def read(path):
    return json.loads(path.read_bytes())


def lock(path):
    return {"path": path.name, "sha256": sha(path.read_bytes())}


def declared_record(label):
    return {"bytes": 708, "mtime_ns": 612, "inode": 3, "sha256": sha(label.encode())}


def historical_writer_file(name):
    # The synthetic writer is the historical producer recorded by these receipts.
    preserved = {
        "scripts/run_260213_longitudinal_pilot.py": "docs/reference_source/36cc9830/pilot.py.txt",
        "src/tmem_align/register.py": "docs/reference_source/36cc9830/register.py.txt",
    }
    return ROOT / preserved.get(name, name)


def writer_source():
    engine = ROOT / "tools/full_dataset_v2"
    project_files = (
        "scripts/run_260213_longitudinal_pilot.py",
        "src/tmem_align/register.py",
        "src/tmem_align/registration_qc.py",
        "src/tmem_align/preprocess.py",
        "src/tmem_align/audit_v1/plate_preflight.py",
    )
    return {
        "project_files": {name: sha(historical_writer_file(name).read_bytes()) for name in project_files},
        "engine_files": {
            name: sha((engine / name).read_bytes())
            for name in ("full_dataset.py", "project_adapter.py")
        },
        "head": "0" * 40,
        "origin_main_at_capture": "0" * 40,
        "dirty_status": "",
        "python": "test-only",
        "executable": "/nonexistent/test-python",
        "package_versions": {},
    }


def source_ids(group):
    return {
        frame[role + "_source_id"]
        for frame in group["frames"]
        if frame["status"] == "observed"
        for role in ("original", "registered")
    }


@pytest.fixture
def configured(tmp_path):
    bundle, _ = fixture_generator.generate("development")
    bundle["groups"] = bundle["groups"][:3]
    assert len({group["well"] for group in bundle["groups"]}) == 2
    bundle["selection"]["case_ids"] = [g["case_id"] for g in bundle["groups"]]
    profile = read(ROOT / "tools/full_dataset_v2/february.profile.json")
    profile["modality"] = "fluorescence"
    profile["days"] = [day for day in DAYS if day != SKIPPED_DAY]
    profile["processing"]["array_storage"] = "npy.gz"
    bundle["provenance"]["config_sha256"] = object_sha(profile)
    manifest = {
        "schema": PR15,
        "repo": str(ROOT),
        "raw_root": RAW_ROOT,
        "out_root": OUT_ROOT,
        "profile": profile,
        "source": writer_source(),
        "tasks": [],
        "declared_positions": 3 * len(profile["days"]),
        "mapped_positions": 3 * len(profile["days"]),
        "inventory_positions_by_modality": {
            "fluorescence": 3 * len(profile["days"]),
            "brightfield": 0,
        },
        "all_declared_positions_mapped": True,
        "planned_modality": "fluorescence",
        "subset_requested": True,
        "unmapped_positions": [],
        "whole_well_coverage_verified": False,
        "accepted_identities": 0,
    }
    sources = {source["id"]: source for source in bundle["sources"]}
    completions, qc_docs, remap_docs = {}, {}, {}
    for i, group in enumerate(bundle["groups"]):
        group["site_or_scope"] = "invented-field-" + str(i)
        well, site = scope(group)
        task_id = well + "__" + site
        task = {
            "id": task_id,
            "well": well,
            "site": site,
            "scope": "field_series",
            "observations": [],
        }
        manifest["tasks"].append(task)
        inputs, outputs, qc_visits, remaps = {}, {}, [], []
        completions[task_id] = {
            "schema": PR15,
            "status": "completed",
            "id": task_id,
            "inputs": inputs,
            "outputs": outputs,
            "accepted_identities": 0,
            "result": {"scope": "field_series", "days": profile["days"]},
        }
        qc_docs[task_id] = {
            "visits": qc_visits,
            "common_crop": [11, 20, 23, 31],
            "policy": "test-only",
            "resolved_parameters": {},
        }
        remap_docs[task_id] = remaps
        for frame in group["frames"]:
            day = frame["day"]
            if day == SKIPPED_DAY:
                frame.clear()
                frame.update(
                    day=day,
                    time_index=DAYS.index(day),
                    status="missing",
                    registration_qc="missing",
                    flags=["INVENTED_MISSING"],
                    detections=[],
                )
                continue
            raw = f"{RAW_ROOT}/{well}-Day{day}.nd2"
            evidence = f"{RAW_ROOT}/{well}-site-evidence.json"
            registered_name = f"day{day:02}_registered.npy.gz"
            registered = f"{OUT_ROOT}/{task_id}/artifacts/{registered_name}"
            original_record, evidence_record = declared_record(raw), declared_record(evidence)
            inputs[raw], inputs[evidence] = original_record, evidence_record
            outputs[registered_name] = {"bytes": 120, "sha256": sha(registered.encode())}
            # Two distinct physical site selectors share one detector container/hash.
            p = 1 if i == 1 else 0
            size_y, size_x = group["shape_yx"]
            axes = {"P": 2 if i < 2 else 1, "T": 1, "C": 3, "Y": size_y, "X": size_x}
            native = (
                ["GFP-488", "Hoechst-405", "mCherry-561"]
                if day % 2
                else ["mCherry-561", "GFP-488", "Hoechst-405"]
            )
            channel_map = dict(
                zip(CHANNELS, ("Hoechst-405", "mCherry-561", "GFP-488"), strict=True)
            )
            remap = [native.index(channel_map[channel]) for channel in CHANNELS]
            stat = {key: val for key, val in original_record.items() if key != "sha256"}
            task["observations"].append(
                {
                    "path": raw,
                    "well": well,
                    "site": site,
                    "day": day,
                    "position": p,
                    "time": 0,
                    "z": 0,
                    "channel_map": channel_map,
                    "evidence": {
                        "path": evidence,
                        "sha256": evidence_record["sha256"],
                        "reason": "invented stage-position verification for software test",
                    },
                    "header": {
                        "path": raw,
                        "well": well,
                        "day": day,
                        "sizes": axes,
                        "axis_order": list(axes),
                        "channels": native,
                        "stat": {**stat, "device": 17},
                        "modality": "fluorescence",
                        "error": None,
                        "dtype": "uint16",
                        "is_rgb": False,
                        "position_axis_present": True,
                        "declared_positions": axes["P"],
                    },
                }
            )
            remaps.append(
                {
                    "day": day,
                    "site": site,
                    "source_channel_names": native,
                    "canonical_channels": CHANNELS,
                    "canonical_to_source_indices": remap,
                    "selection": {"P": p, "T": 0, "Z": 0},
                    "pixel_interpretation": "no projection, no rescale, exact selected detector pixels",
                }
            )
            dy, dx = -1.75, 3.125
            failed = i == 0 and day == DAYS[1]
            # Keep failed visit evidence while excluding it from eligible comparisons.
            frame["registration_qc"] = "fail" if failed else "pass"
            qc_visits.append(
                {
                    "timepoint_day": day,
                    "well": well,
                    "qc_pass": not failed,
                    "well_registration_qc_pass": not failed,
                    "registration_channel": "488",
                    "estimated_y_shift": dy,
                    "estimated_x_shift": dx,
                }
            )
            original = sources[frame["original_source_id"]]
            original.update(
                path=raw,
                container_id=raw,
                sha256=original_record["sha256"],
                selector=f"series=NA;scene=NA;position={p};t=0;z=NA;c={remap[2]}",
            )
            derived = sources[frame["registered_source_id"]]
            derived.update(
                path=registered,
                container_id=registered,
                sha256=outputs[registered_name]["sha256"],
                selector="series=NA;scene=NA;position=NA;t=NA;z=NA;c=2",
            )
            frame["transform"].update(
                matrix=[[1, 0, dx], [0, 1, dy], [0, 0, 1]],
                evidence="invented PR15 QC",
                assurance="INVENTED_TEST_ONLY",
            )
            # A complete explicitly empty 488 roster remains an observed visit.
            if i == 2 and day == DAYS[-1]:
                frame["detections"] = []
    used = set().union(*(source_ids(group) for group in bundle["groups"]))
    bundle["sources"] = [source for source in bundle["sources"] if source["id"] in used]
    bundle, evidence = packet(bundle, authentic=True)
    baseline = bundle["baseline"]
    for row in evidence["visits"]:
        del row["checks"][AUTH]
    lineage = {key: bundle[key] for key in ("provenance", "selection", "sources", "groups")}
    lineage.update(
        schema_version="tmem.registered_admission_lineage.v1",
        clearance_receipt_id=RECEIPT,
        experiment_id=evidence["experiment_id"],
        plate_id=evidence["plate_id"],
        visits=evidence["visits"],
    )
    detection_visits = []
    for group in lineage["groups"]:
        well, site = scope(group)
        for frame in group["frames"]:
            rows = frame.pop("detections")
            if frame["status"] != "observed":
                continue
            source_id = frame["registered_source_id"]
            detection_visits.append(
                {
                    "well": well,
                    "site_or_scope": site,
                    "day": frame["day"],
                    "registered_source_id": source_id,
                    "registered_frame_id": frame["registered_frame_id"],
                    "registered_sha256": sources[source_id]["sha256"],
                    "complete": True,
                    "receipt_ref": RECEIPT,
                    "detections": rows,
                }
            )
    manifest["manifest_sha256"] = object_sha(manifest)
    config = {"schema_version": "tmem.registered_admission_export.v1", "tasks": []}
    for role, value in {
        "manifest": manifest,
        "lineage": lineage,
        "production": baseline,
        "detections": {
            "schema_version": "tmem.registered_488_detection_roster.v1",
            "visits": detection_visits,
        },
    }.items():
        config[role] = lock(save(tmp_path / (role + ".json"), value))
    for task in manifest["tasks"]:
        tid = task["id"]
        receipt = completions[tid]
        receipt["manifest_sha256"] = manifest["manifest_sha256"]
        receipt["binding"] = object_sha(
            {"manifest": manifest["manifest_sha256"], "task": task, "inputs": receipt["inputs"]}
        )
        payload = {"task_id": tid}
        for key, filename, value in (("qc", QC, qc_docs[tid]), ("remaps", REMAP, remap_docs[tid])):
            path = save(tmp_path / (tid + "-" + filename), value)
            payload[key] = lock(path)
            receipt["outputs"][filename] = {
                "bytes": path.stat().st_size,
                "sha256": payload[key]["sha256"],
            }
        payload["completed"] = lock(save(tmp_path / (tid + "-COMPLETED.json"), receipt))
        config["tasks"].append(payload)
    return save(tmp_path / "profile.json", config)


def entry_point(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.main


def bridge(command, config, out, *, clearance=None, expected=None):
    args = [command, "--config", str(config), "--out", str(out)]
    if clearance is not None:
        args.extend(
            [
                "--clearance",
                str(clearance),
                "--expected-clearance-sha256",
                expected or lock(clearance)["sha256"],
            ]
        )
    return entry_point(CLI)(args)


def prepare(config, out):
    assert bridge("prepare", config, out) == 0
    assert {p.name for p in out.iterdir()} == {"clearance-request.json"}
    return out / "clearance-request.json"


def authored_test_clearance(request, target):
    proposal = read(request)
    assert proposal["schema_version"] == "tmem.registered_admission_clearance_request.v1"
    assert proposal["decision"] == "NOT_AUTHORIZED"
    assert "authority_ref" not in proposal
    binding_keys = (
        "purpose",
        "evidence_type",
        "receipt_id",
        "experiment_id",
        "plate_id",
        "bundle_sha256",
        "evidence_sha256",
        "sources",
    )
    return save(
        target,
        {
            **{key: proposal[key] for key in binding_keys},
            "schema_version": "tmem.phase6_local_clearance.v1",
            "decision": "APPROVED",
            "authority_ref": "invented-authorization-for-this-software-test-only",
        },
    )


def denial(command, config, out, capsys, *, clearance=None, expected=None):
    with pytest.raises(SystemExit) as error:
        bridge(command, config, out, clearance=clearance, expected=expected)
    assert error.value.code == 2
    message = capsys.readouterr()
    assert not message.out
    assert message.err and NO_IMAGE not in message.err
    assert not out.exists()
    return message.err


def test_bridge_prepare_exact_export_and_researcher_preflight_run(
    tmp_path, configured, monkeypatch, capsys
):
    forbid_source_access(monkeypatch)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    out = tmp_path / "export"
    with monkeypatch.context() as gate:
        gate.setattr(tracking, "_evaluate", forbidden_match)
        request = prepare(configured, tmp_path / "request")
        same = prepare(configured, tmp_path / "same-request")
        assert request.read_bytes() == same.read_bytes()
        assert not (request.parent / "researcher-workflow.json").exists()
        clearance = authored_test_clearance(request, tmp_path / "written-clearance.json")
        assert bridge("export", configured, out, clearance=clearance) == 0
        second = tmp_path / "second-export"
        assert bridge("export", configured, second, clearance=clearance) == 0
        capsys.readouterr()
        profile = out / "researcher-workflow.json"
        assert entry_point(WORKFLOW_CLI)(["preflight", "--config", str(profile)]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["admission_status"] == "VERIFIED"
        assert report["tracking"] == "NOT_RUN"
        assert report["authentic_accuracy"] == "NOT_EVALUATED"
        assert report["admitted_wells"] == 2 and report["admitted_pairs"] > 0
    files = {p.name for p in out.iterdir()}
    assert files == {
        "bundle.json",
        "admission-evidence.json",
        "written-clearance.json",
        "researcher-workflow.json",
        "completion.json",
    }
    assert all((out / f).read_bytes() == (second / f).read_bytes() for f in files)
    assert (out / "written-clearance.json").read_bytes() == clearance.read_bytes()
    proposal = read(request)
    assert proposal["bundle_sha256"] == lock(out / "bundle.json")["sha256"]
    assert proposal["evidence_sha256"] == lock(out / "admission-evidence.json")["sha256"]
    completion = read(out / "completion.json")
    assert completion["status"] == "EXACT_PACKET_ADMITTED"
    assert completion["tracking"] == "NOT_RUN"
    assert completion["authentic_accuracy"] == "NOT_EVALUATED"
    assert completion["inputs"]["authorization_sha256"] == lock(clearance)["sha256"]
    for name in ("acquisition_metadata_sha256", "task_receipt_sha256"):
        assert completion[name] == proposal[name]
    assert (
        completion["acquisition_metadata_sha256"]["manifest"]
        == lock(tmp_path / "manifest.json")["sha256"]
    )
    assert len(proposal["sources"]) == 48
    artifact = read(out / "bundle.json")
    frames = [frame for group in artifact["groups"] for frame in group["frames"]]
    assert len(frames) == 27
    assert (
        sorted(frame["day"] for frame in frames if frame["status"] == "missing")
        == [SKIPPED_DAY] * 3
    )
    assert [frame["day"] for frame in frames if frame["registration_qc"] == "fail"] == [DAYS[1]]
    assert any(frame["status"] == "observed" and not frame["detections"] for frame in frames)
    assert all(row["channel"] == "488" for frame in frames for row in frame["detections"])
    assert all(not (p.stat().st_mode & 0o077) for p in (out, *out.iterdir()))
    assert all((tmp_path / name).read_bytes() == data for name, data in before.items())
    diagnostics = tmp_path / "diagnostics"
    assert (
        entry_point(WORKFLOW_CLI)(["run", "--config", str(profile), "--out", str(diagnostics)]) == 0
    )
    assert "Agreement-only" in capsys.readouterr().out
    adapter = read(diagnostics / "adapter_manifest.json")
    assert adapter["accuracy"] == "NOT_EVALUATED" and adapter["reference_labels"] == "UNAVAILABLE"
    assert (diagnostics / "track_hypotheses.json").is_file()
    assert (diagnostics / "blinded_review_queue.json").is_file()


def test_generated_488_rows_need_independent_roster_and_exact_frozen_links(
    tmp_path, configured, monkeypatch, capsys
):
    forbid_source_access(monkeypatch)
    lineage = read(tmp_path / "lineage.json")
    group = lineage["groups"][2]
    well, site = scope(group)
    frame = next(f for f in group["frames"] if f["day"] == DAYS[-2])
    sources = {
        (row["id"], row["frame_id"]): row for row in lineage["sources"]
    }
    request, _ = roster_request(registered=True)
    request.update(
        evidence_type="SOURCE_BOUND_488",
        fixture=None,
        well=well,
        site_or_scope=site,
        day=frame["day"],
        transform=frame["transform"],
        registration_qc=frame["registration_qc"],
    )
    for role in ("original", "registered"):
        source = sources[(frame[role + "_source_id"], frame[role + "_frame_id"])]
        request[role].update({k: source[k] for k in request[role] if k != "acquisition_id"})
    visit = next(
        v for v in lineage["visits"] if (*scope(v), v["day"]) == (well, site, frame["day"])
    )
    request["original"]["acquisition_id"] = visit["acquisition_id"]
    image = np.zeros(request["registered"]["shape_yx"], dtype=np.uint16)
    image[5:15, 6:16] = 100
    image[25:36, 30:41] = 125
    stream = io.BytesIO()
    np.save(stream, image, allow_pickle=False)
    payload = stream.getvalue()
    request["plane"] = plane_lock(payload)
    result, _ = roster.build_observation(request, payload)
    draft = result["registered_draft"]
    assert len(draft["detections"]) == 2 and not draft["complete"]
    key = well, site, frame["day"]

    def set_visit(document, replacement):
        matching = [
            i for i, r in enumerate(document["visits"]) if (*scope(r), r["day"]) == key
        ]
        index, = matching
        document["visits"][index] = replacement

    relock(configured, "detections", lambda doc: set_visit(doc, draft))
    message = denial("prepare", configured, tmp_path / "draft-denied", capsys)
    assert "complete bound 488 detection roster" in message

    # Deliberately separate authored-in-test dispositions from the exporter.
    # These do not stand for an authentic custodian review or frozen-tracker run.
    attested_fixture = dict(draft, complete=True, receipt_ref=RECEIPT)
    relock(configured, "detections", lambda doc: set_visit(doc, attested_fixture))
    old_out = tmp_path / "old-baseline-denied"
    with pytest.raises(ValueError, match="Recorded baseline population mismatch"):
        exporter.prepare(configured, old_out)
    assert not old_out.exists()

    detection_rows = {
        (*scope(v), v["day"]): v["detections"] for v in read(tmp_path / "detections.json")["visits"]
    }
    for g in lineage["groups"]:
        for f in g["frames"]:
            f["detections"] = detection_rows.get((*scope(g), f["day"]), [])
    bundle = {
        "schema_version": sparse.SCHEMA,
        **{k: lineage[k] for k in ("provenance", "selection", "sources", "groups")},
    }
    fixture, _ = packet(bundle, authentic=True)
    frozen = fixture["baseline"]
    ids = {d["detection_id"] for d in draft["detections"]}
    assert ids <= {link["from_detection"] for link in frozen["links"]}
    incomplete = dict(
        frozen, links=[r for r in frozen["links"] if r["from_detection"] not in ids]
    )
    relock(configured, "production", lambda doc: doc.update(incomplete))
    incomplete_out = tmp_path / "incomplete-links-denied"
    with pytest.raises(ValueError, match="Incomplete cohort"):
        exporter.prepare(configured, incomplete_out)
    assert not incomplete_out.exists()
    relock(configured, "production", lambda doc: doc.update(frozen))
    request_path = prepare(configured, tmp_path / "prepared")
    approved = authored_test_clearance(request_path, tmp_path / "invented-test-approval.json")
    output = tmp_path / "fixture-export"
    assert bridge("export", configured, output, clearance=approved) == 0
    exported = read(output / "bundle.json")
    rows = next(
        f["detections"]
        for g in exported["groups"] if scope(g) == (well, site)
        for f in g["frames"] if f["day"] == key[2]
    )
    assert rows == draft["detections"]
    assert read(output / "completion.json")["authentic_accuracy"] == "NOT_EVALUATED"


@pytest.mark.parametrize(
    "fault",
    [
        "request-not-approval",
        "wrong-receipt",
        "wrong-roster",
        "wrong-bundle",
        "changed-bytes",
        "absent",
    ],
)
def test_export_refuses_nonexact_clearance(tmp_path, configured, monkeypatch, capsys, fault):
    forbid_source_access(monkeypatch)
    monkeypatch.setattr(tracking, "_evaluate", forbidden_match)
    request = prepare(configured, tmp_path / "request")
    capsys.readouterr()
    output = tmp_path / "denied"
    if fault == "absent":
        denial("export", configured, output, capsys)
        return
    if fault == "request-not-approval":
        denial("export", configured, output, capsys, clearance=request)
        return
    approval = authored_test_clearance(request, tmp_path / "written-clearance.json")
    record = read(approval)
    expected = None
    if fault == "wrong-receipt":
        record["receipt_id"] += "-wrong"
    elif fault == "wrong-roster":
        record["sources"].pop()
    elif fault == "wrong-bundle":
        record["bundle_sha256"] = "e" * 64
    else:
        expected = lock(approval)["sha256"]
        record["authority_ref"] += "-changed-after-lock"
    save(approval, record)
    denial("export", configured, output, capsys, clearance=approval, expected=expected)


def relock(configured, role, edit, *, task_index=None, rebind_output=None):
    profile = read(configured)
    location = profile if task_index is None else profile["tasks"][task_index]
    path = configured.parent / location[role]["path"]
    payload = read(path)
    edit(payload)
    location[role] = lock(save(path, payload))
    save(configured, profile)
    if rebind_output is not None:
        item = {"bytes": path.stat().st_size, "sha256": location[role]["sha256"]}
        relock(
            configured,
            "completed",
            lambda doc: doc["outputs"].update({rebind_output: item}),
            task_index=task_index,
        )


def edit_manifest(configured, mutate):
    def change(document):
        mutate(document)
        document.pop("manifest_sha256")
        document["manifest_sha256"] = object_sha(document)

    relock(configured, "manifest", change)
    manifest = read(configured.parent / read(configured)["manifest"]["path"])
    for i, task in enumerate(manifest["tasks"]):

        def rebind(doc, task=task):
            doc["manifest_sha256"] = manifest["manifest_sha256"]
            doc["binding"] = object_sha(
                {"manifest": manifest["manifest_sha256"], "task": task, "inputs": doc["inputs"]}
            )

        relock(configured, "completed", rebind, task_index=i)


@pytest.mark.parametrize(
    ("role", "fault"),
    [
        ("lineage", "original-selector"),
        ("lineage", "registered-selector"),
        ("lineage", "original-hash"),
        ("lineage", "registered-hash"),
        ("lineage", "shift-sign"),
        ("lineage", "wrong-shape"),
        ("lineage", "invented-auth"),
        ("lineage", "aliased-source"),
        ("lineage", "omitted-visit"),
        ("detections", "incomplete-roster"),
        ("detections", "missing-roster"),
        ("detections", "wrong-owner"),
        ("detections", "reporter-field"),
        ("detections", "nonfinite"),
        ("detections", "duplicate-roster"),
        ("production", "missing-disposition"),
        ("production", "wrong-fingerprint"),
    ],
)
def test_prepare_refuses_malformed_or_unbound_evidence(
    tmp_path, configured, monkeypatch, capsys, role, fault
):
    forbid_source_access(monkeypatch)
    monkeypatch.setattr(tracking, "_evaluate", forbidden_match)

    def damage(doc):
        if role == "lineage":
            frame, other = doc["groups"][0]["frames"][:2]
            by_id = {s["id"]: s for s in doc["sources"]}
            raw, registered = (by_id[frame[p + "_source_id"]] for p in ("original", "registered"))
            if fault == "original-selector":
                raw["selector"] = raw["selector"].replace("t=0", "t=1")
            elif fault == "registered-selector":
                registered["selector"] = registered["selector"].replace("c=2", "c=1")
            elif fault == "original-hash":
                raw["sha256"] = "d" * 64
            elif fault == "registered-hash":
                registered["sha256"] = "d" * 64
            elif fault == "shift-sign":
                frame["transform"]["matrix"][1][2] *= -1
            elif fault == "wrong-shape":
                frame["transform"]["source_shape_yx"][0] -= 1
            elif fault == "invented-auth":
                doc["visits"][0]["checks"][AUTH] = {"status": "VERIFIED", "receipt_ref": RECEIPT}
            elif fault == "aliased-source":
                second = by_id[other["original_source_id"]]
                second.update({k: raw[k] for k in ("path", "container_id", "sha256", "selector")})
            elif fault == "omitted-visit":
                doc["groups"][0]["frames"].pop(0)
        elif role == "detections":
            visit = doc["visits"][0]
            first = visit["detections"][0]
            if fault == "incomplete-roster":
                visit["complete"] = False
            elif fault == "missing-roster":
                doc["visits"].pop(0)
            elif fault == "wrong-owner":
                first["source_id"] = doc["visits"][1]["registered_source_id"]
            elif fault == "reporter-field":
                first["mcherry_intensity"] = 5
            elif fault == "nonfinite":
                first["x_px"] = float("nan")
            elif fault == "duplicate-roster":
                doc["visits"].append(visit)
        elif fault == "missing-disposition":
            doc["links"].pop(0)
        else:
            doc["implementation_sha256"] = "d" * 64

    relock(configured, role, damage)
    denial("prepare", configured, tmp_path / "not-created", capsys)


@pytest.mark.parametrize(
    "fault",
    [
        "stale-binding",
        "stale-remap",
        "registered-array-hash",
        "wrong-qc",
        "projected-field",
        "wrong-remap",
        "mosaic",
        "brightfield",
        "changed-writer",
        "integrated-writer-without-historical-receipt",
        "site-proof-hash",
    ],
)
def test_prepare_refuses_bad_or_unsupported_pr15_receipts(
    tmp_path, configured, monkeypatch, capsys, fault
):
    forbid_source_access(monkeypatch)
    monkeypatch.setattr(tracking, "_evaluate", forbidden_match)
    if fault == "stale-binding":
        relock(configured, "completed", lambda doc: doc.update(binding="d" * 64), task_index=0)
    elif fault == "stale-remap":
        relock(configured, "remaps", lambda doc: doc.reverse(), task_index=0)
    elif fault == "registered-array-hash":
        relock(
            configured,
            "completed",
            lambda doc: doc["outputs"]["day08_registered.npy.gz"].update(sha256="d" * 64),
            task_index=0,
        )
    elif fault == "wrong-qc":
        relock(
            configured,
            "qc",
            lambda doc: doc["visits"][0].update(well_registration_qc_pass=False),
            task_index=0,
            rebind_output=QC,
        )
    elif fault == "projected-field":
        relock(
            configured,
            "remaps",
            lambda doc: doc[0].update(pixel_interpretation="max projection"),
            task_index=0,
            rebind_output=REMAP,
        )
    elif fault == "wrong-remap":
        relock(
            configured,
            "remaps",
            lambda doc: doc[0].update(canonical_to_source_indices=[0, 2, 1]),
            task_index=0,
            rebind_output=REMAP,
        )
    elif fault == "mosaic":
        edit_manifest(configured, lambda doc: doc["tasks"][0].update(scope="well_mosaic_series"))
    elif fault == "brightfield":
        edit_manifest(configured, lambda doc: doc.update(planned_modality="brightfield"))
    elif fault == "integrated-writer-without-historical-receipt":
        live = {
            "scripts/run_260213_longitudinal_pilot.py": "053a8ae1c29fa3ffb8a8b4e161b5d11b1640cf23455fb262345e6afea6f636bd",
            "src/tmem_align/register.py": "4ad8e22f1c74fe013c968b2ecd531401ac566003a34b205eec80d831be73d230",
        }
        edit_manifest(configured, lambda doc: doc["source"]["project_files"].update(live))
    elif fault == "changed-writer":
        edit_manifest(
            configured,
            lambda doc: doc["source"]["engine_files"].update({"project_adapter.py": "d" * 64}),
        )
    else:
        edit_manifest(
            configured,
            lambda doc: doc["tasks"][0]["observations"][0]["evidence"].update(sha256="d" * 64),
        )
    denial("prepare", configured, tmp_path / "not-created", capsys)


@pytest.mark.parametrize(
    "fault", ["symlink", "traversal", "glob", "duplicate-json", "unlocked-change", "duplicate-task"]
)
def test_cli_denies_unsafe_or_changed_metadata_paths(tmp_path, configured, fault):
    profile = read(configured)
    file = tmp_path / profile["manifest"]["path"]
    if fault == "symlink":
        alias = tmp_path / "manifest-link.json"
        alias.symlink_to(file)
        profile["manifest"]["path"] = alias.name
    elif fault == "traversal":
        profile["manifest"]["path"] = "../" + tmp_path.name + "/" + file.name
    elif fault == "glob":
        profile["manifest"]["path"] = "mani*.json"
    elif fault == "duplicate-task":
        profile["tasks"].append(profile["tasks"][0])
    elif fault == "unlocked-change":
        file.write_bytes(file.read_bytes() + b" ")
    else:
        file.write_bytes(file.read_bytes().replace(b"{", b'{"schema":"duplicate",', 1))
        profile["manifest"] = lock(file)
    save(configured, profile)
    out = tmp_path / "not-created"
    result = subprocess.run(
        [sys.executable, "-B", str(CLI), "prepare", "--config", str(configured), "--out", str(out)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 2, result.stderr
    assert not out.exists() and not result.stdout
    assert NO_IMAGE not in result.stderr and str(tmp_path) not in result.stderr


@pytest.mark.parametrize(
    "variant", ["exact", "missing", "wrong-digest", "wrong-channels", "no-provenance"]
)
def test_calibration_is_metadata_bound_to_completed_task(
    tmp_path, configured, monkeypatch, variant
):
    forbid_source_access(monkeypatch)
    calibration = f"{RAW_ROOT}/test-only-flatfield.npy"
    provenance = "test-only flat-field receipt"
    declared = declared_record(calibration)
    spec = {
        "path": calibration,
        "sha256": declared["sha256"],
        "provenance": None if variant == "no-provenance" else provenance,
        "channels": ["488", "561", "405"] if variant == "wrong-channels" else CHANNELS,
    }

    def add_calibration(manifest):
        manifest["tasks"][0]["observations"][0]["calibration"] = {"flatfield": spec}

    edit_manifest(configured, add_calibration)
    manifest = read(tmp_path / "manifest.json")

    def add_completed_input(receipt):
        if variant != "missing":
            receipt["inputs"][calibration] = {
                **declared,
                "sha256": "d" * 64 if variant == "wrong-digest" else declared["sha256"],
            }
        receipt["binding"] = object_sha(
            {
                "manifest": manifest["manifest_sha256"],
                "task": manifest["tasks"][0],
                "inputs": receipt["inputs"],
            }
        )

    relock(configured, "completed", add_completed_input, task_index=0)
    out = tmp_path / "request"
    if variant == "exact":
        exporter.prepare(configured, out)
        assert read(out / "clearance-request.json")["decision"] == "NOT_AUTHORIZED"
    else:
        with pytest.raises(ValueError):
            exporter.prepare(configured, out)
        assert not out.exists()


def test_relabeling_container_cannot_reuse_detector_observation_across_sites(
    tmp_path, configured, monkeypatch
):
    forbid_source_access(monkeypatch)
    # D01 has two legitimate sites in one detector stack; make the second site
    # claim the exact first position, even though its declared container differs.
    edit_manifest(configured, lambda doc: doc["tasks"][1]["observations"][0].update(position=0))
    relock(
        configured,
        "remaps",
        lambda doc: doc[0]["selection"].update(P=0),
        task_index=1,
        rebind_output=REMAP,
    )

    def duplicate_observation(lineage):
        scope_one, scope_two = lineage["groups"][:2]
        assert scope_one["well"] == scope_two["well"]
        raw_by_id = {value["id"]: value for value in lineage["sources"]}
        first, second = (
            raw_by_id[group["frames"][0]["original_source_id"]] for group in (scope_one, scope_two)
        )
        assert first["path"] == second["path"] and first["sha256"] == second["sha256"]
        assert first["selector"] != second["selector"]
        second.update(selector=first["selector"], container_id="invented-alias-container-name")

    relock(configured, "lineage", duplicate_observation)
    lineage = read(tmp_path / "lineage.json")
    roster = {
        (*scope(visit), visit["day"]): visit["detections"]
        for visit in read(tmp_path / "detections.json")["visits"]
    }
    for group in lineage["groups"]:
        for frame in group["frames"]:
            frame["detections"] = roster.get((*scope(group), frame["day"]), [])
    population = sparse.population_digest(
        {
            "schema_version": sparse.SCHEMA,
            "evidence_type": "AUTHENTIC_SOURCE_METADATA",
            **{k: lineage[k] for k in ("provenance", "selection", "sources", "groups")},
        }
    )
    relock(configured, "production", lambda doc: doc.update(population_sha256=population))
    output = tmp_path / "not-created"
    with pytest.raises(
        ValueError, match="Conflicting indexed locator observation ownership or digest"
    ):
        exporter.prepare(configured, output)
    assert not output.exists()


@pytest.mark.parametrize("alias", ["direct", "case", "symlink"])
def test_prepare_will_not_create_an_output_under_checkout(
    tmp_path, configured, monkeypatch, capsys, alias
):
    # Exercise the guard against an isolated stand-in checkout, not the shared tree.
    checkout = tmp_path / "StandInCheckout"
    for relative in (
        "tools/full_dataset_v2/full_dataset.py",
        "tools/full_dataset_v2/project_adapter.py",
        "scripts/run_260213_longitudinal_pilot.py",
        "src/tmem_align/register.py",
        "src/tmem_align/registration_qc.py",
        "src/tmem_align/preprocess.py",
        "src/tmem_align/audit_v1/plate_preflight.py",
    ):
        candidate = checkout / relative
        candidate.parent.mkdir(exist_ok=True, parents=True)
        candidate.write_bytes(historical_writer_file(relative).read_bytes())
    monkeypatch.setattr(exporter, "REPO", checkout)
    if alias == "direct":
        parent = checkout
    elif alias == "case":
        parent = tmp_path / checkout.name.lower()
        if not parent.exists() or not parent.samefile(checkout):
            parent.mkdir()
            assert not parent.samefile(checkout)
            proposal = read(prepare(configured, parent / "new-output"))
            assert proposal["decision"] == "NOT_AUTHORIZED"
            assert "authority_ref" not in proposal
            assert not (checkout / "new-output").exists()
            return
    else:
        parent = tmp_path / "linked-checkout"
        parent.symlink_to(checkout, target_is_directory=True)
    denial("prepare", configured, parent / "new-output", capsys)
    assert not (parent / "new-output").exists()
    assert not (checkout / "new-output").exists()
