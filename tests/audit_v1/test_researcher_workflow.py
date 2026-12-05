"""Exercise researcher entry points using invented declarations only."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_phase6_admission_adapter import (
    NO_IMAGE,
    forbid_source_access,
    forbidden_match,
    lock_files,
    packet,
)
from test_phase6_admission_adapter import (
    invented as phase6_invented,
)

from tmem_align import researcher as WORKFLOW
from tmem_align.audit_v1 import phase6_tracking as tracking

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "scripts/researcher_workflow.py"
invented = phase6_invented


def write_profile(directory, paths, locks, *, absolute=False):
    cfg = {"schema_version": "tmem.researcher_workflow.v1"}
    for role, p in zip(("bundle", "evidence", "authorization"), paths, strict=True):
        cfg[role] = {
            "path": str(p) if absolute else p.name,
            "sha256": locks[f"expected_{role}_sha256"],
        }
    target = directory / "profile.json"
    target.write_text(json.dumps(cfg), encoding="utf-8")
    return target


@pytest.fixture
def configured(tmp_path, invented):
    paths, locks = lock_files(tmp_path, *packet(invented, authentic=True))
    return write_profile(tmp_path, paths, locks), paths, locks


def invoke_blocked(args, capsys):
    with pytest.raises(SystemExit) as error:
        WORKFLOW.main(args)
    assert error.value.code == 2
    output = capsys.readouterr()
    assert not output.out
    assert "RESEARCHER_WORKFLOW_BLOCKED" in output.err
    return output.err


def test_exact_preflight_is_read_only_and_relative_to_the_profile(
    tmp_path, configured, monkeypatch, capsys
):
    config, paths, locks = configured
    unrelated = tmp_path / "unrelated-cwd"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    forbid_source_access(monkeypatch)
    monkeypatch.setattr(tracking, "_evaluate", forbidden_match)
    before = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*.json")}
    all_paths = sorted(tmp_path.rglob("*"))
    assert WORKFLOW.main(["preflight", "--config", str(config)]) == 0
    message = capsys.readouterr().out
    report = json.loads(message)
    assert report["admission_status"] == "VERIFIED"
    assert report["admitted_wells"] >= 2 and report["admitted_pairs"] > 0
    assert report["tracking"] == "NOT_RUN"
    assert report["authentic_accuracy"] == "NOT_EVALUATED"
    assert report["experimental_affine"] is False
    assert NO_IMAGE not in message and str(tmp_path) not in message
    assert all(
        locks[f"expected_{role}_sha256"] in message
        for role in ("bundle", "evidence", "authorization")
    )
    assert sorted(tmp_path.rglob("*")) == all_paths
    assert before == {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*.json")}
    assert set(paths) <= set(all_paths)


def test_run_yields_diagnostics_not_validated_export(tmp_path, configured, monkeypatch, capsys):
    _, paths, locks = configured
    config = write_profile(tmp_path, paths, locks, absolute=True)
    forbid_source_access(monkeypatch)
    out = tmp_path / "diagnostics"
    assert WORKFLOW.main(["run", "--config", str(config), "--out", str(out)]) == 0
    message = capsys.readouterr().out
    assert "Agreement-only" in message and "blinded_review_queue.json" in message
    assert NO_IMAGE not in message and str(tmp_path) not in message
    manifest = json.loads((out / "adapter_manifest.json").read_bytes())
    assert manifest["accuracy"] == "NOT_EVALUATED"
    assert manifest["reference_labels"] == "UNAVAILABLE"
    assert manifest["experimental_affine"] is False
    assert tracking.RESCUE not in manifest["methods"]
    assert {p.name for p in out.iterdir()} == {
        "adapter_manifest.json",
        "association_outcomes.json",
        "blinded_review_queue.json",
        "track_hypotheses.json",
        "visit_ledger.json",
    }


@pytest.mark.parametrize("problem", ["bad-approval", "changed-after-preflight", "invented-mode"])
def test_preflight_and_run_require_identical_exact_gates(
    tmp_path, configured, invented, monkeypatch, capsys, problem
):
    config, paths, locks = configured
    monkeypatch.setattr(tracking, "_evaluate", forbidden_match)
    if problem == "bad-approval":
        clearance = json.loads(paths[2].read_bytes())
        clearance["purpose"] = "not-authorized"
        paths[2].write_text(json.dumps(clearance), encoding="utf-8")
        locks["expected_authorization_sha256"] = hashlib.sha256(paths[2].read_bytes()).hexdigest()
        write_profile(tmp_path, paths, locks)
    elif problem == "changed-after-preflight":
        assert WORKFLOW.main(["preflight", "--config", str(config)]) == 0
        capsys.readouterr()
        with paths[0].open("a", encoding="utf-8") as stream:
            stream.write(" ")
    else:
        paths, locks = lock_files(tmp_path, *packet(invented))
        write_profile(tmp_path, paths, locks)
    output = tmp_path / "never-created"
    errors = [
        invoke_blocked(["preflight", "--config", str(config)], capsys),
        invoke_blocked(["run", "--config", str(config), "--out", str(output)], capsys),
    ]
    assert errors[0] == errors[1]
    assert not output.exists()
    assert all(str(tmp_path) not in error for error in errors)


@pytest.mark.parametrize(
    "fault",
    [
        "unknown",
        "extra-input-key",
        "duplicate",
        "nonfinite",
        "url",
        "glob",
        "traversal",
        "input-symlink",
        "config-symlink",
        "bad-digest",
        "oversized",
        "fifo",
    ],
)
def test_invalid_config_stops_before_admission(tmp_path, configured, monkeypatch, capsys, fault):
    config, paths, _ = configured

    def fail_admission(*_args, **_kwargs):
        pytest.fail("Invalid config reached admission")

    monkeypatch.setattr(WORKFLOW.adapter, "preflight", fail_admission)
    cfg = json.loads(config.read_bytes())
    if fault == "unknown":
        cfg["experimental_affine"] = True
    elif fault == "extra-input-key":
        cfg["bundle"]["clearance"] = True
    elif fault == "bad-digest":
        cfg["bundle"]["sha256"] = "X" * 64
    elif fault == "input-symlink":
        (tmp_path / "alias.json").symlink_to(paths[0])
        cfg["bundle"]["path"] = "alias.json"
    elif fault in {"url", "glob", "traversal"}:
        cfg["bundle"]["path"] = {
            "url": "https://example.invalid/private.json",
            "glob": "*.json",
            "traversal": "extra/../bundle.json",
        }[fault]
    text = json.dumps(cfg)
    if fault == "duplicate":
        text = text[:-1] + ', "bundle": {}}'
    elif fault == "nonfinite":
        text = text[:-1] + ', "score": NaN}'
    elif fault == "oversized":
        text += " " * (64 * 1024)
    config.write_text(text, encoding="utf-8")
    if fault == "config-symlink":
        alias = tmp_path / "config-alias.json"
        alias.symlink_to(config)
        config = alias
    elif fault == "fifo":
        config = tmp_path / "profile.fifo.json"
        os.mkfifo(config)
    error = invoke_blocked(["preflight", "--config", str(config)], capsys)
    assert "example.invalid" not in error and str(tmp_path) not in error


@pytest.mark.parametrize("kind", ["existing", "symlink", "input-overlap"])
def test_unsafe_output_is_rejected_before_matching(tmp_path, configured, monkeypatch, capsys, kind):
    config, paths, _ = configured
    monkeypatch.setattr(tracking, "_evaluate", forbidden_match)
    destination = tmp_path / "destination"
    if kind == "existing":
        destination.mkdir()
        (destination / "sentinel").write_text("unchanged", encoding="utf-8")
    elif kind == "symlink":
        destination.symlink_to(tmp_path / "missing")
    else:
        destination = paths[0] / "would-be-child"
    error = invoke_blocked(["run", "--config", str(config), "--out", str(destination)], capsys)
    assert "new, non-symlink output" in error
    if kind == "existing":
        assert (destination / "sentinel").read_text(encoding="utf-8") == "unchanged"
    else:
        assert not destination.exists()


@pytest.mark.parametrize("protected_kind", ["checkout", "input"])
def test_output_ancestor_rejects_case_alias_but_accepts_distinct_path(
    tmp_path, monkeypatch, protected_kind
):
    canonical = tmp_path / "ProtectedDirectory"
    canonical.mkdir()
    alias = tmp_path / "protecteddirectory"
    same_directory = alias.exists() and alias.samefile(canonical)
    if not same_directory:
        alias.mkdir()
        assert not alias.samefile(canonical)
    destination = alias / "new-parent" / "new-output"
    if protected_kind == "checkout":
        monkeypatch.setattr(WORKFLOW, "ROOT", canonical)
        inputs = ()
    else:
        receipt = canonical / "input.json"
        receipt.write_text("{}", encoding="utf-8")
        inputs = (receipt,)
        # A true alias would put the output beneath the protected input file.
        if not same_directory:
            (alias / "input.json").mkdir()
        destination = alias / "input.json" / "new-parent" / "new-output"
    if same_directory:
        with pytest.raises(WORKFLOW.WorkflowError, match="new, non-symlink output"):
            WORKFLOW._check_output(destination, inputs)
    else:
        assert WORKFLOW._check_output(destination, inputs) == destination
    assert not destination.exists()
    assert not destination.parent.exists()
    assert set(canonical.iterdir()) == set(inputs)
    if inputs:
        assert inputs[0].read_bytes() == b"{}"


def test_preflight_writes_no_application_bytecode_without_python_b(tmp_path, configured):
    config, _, _ = configured
    prefix = tmp_path / "bytecode-capture"
    env = os.environ.copy()
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    env["PYTHONPYCACHEPREFIX"] = str(prefix)
    result = subprocess.run(
        [sys.executable, str(CLI), "preflight", "--config", str(config)],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert json.loads(result.stdout)["tracking"] == "NOT_RUN"
    application_cache = prefix.joinpath(*ROOT.parts[1:], "src")
    assert not list(application_cache.rglob("*.pyc"))


def test_missing_receipt_is_not_reported_as_an_output_error(tmp_path, configured, monkeypatch, capsys):
    config, paths, _ = configured
    paths[0].unlink()
    output = tmp_path / "never-created"
    monkeypatch.setattr(tracking, "_evaluate", forbidden_match)
    errors = [
        invoke_blocked([command, "--config", str(config), *extra], capsys)
        for command, extra in (("preflight", []), ("run", ["--out", str(output)]))
    ]
    assert errors[0] == errors[1]
    assert "three JSON inputs" in errors[0]
    assert not output.exists()


def test_fresh_user_help_and_standalone_demo(tmp_path):
    command = [sys.executable, "-B", str(CLI)]
    help_output = subprocess.run(
        [*command, "--help"], cwd=tmp_path, check=True, capture_output=True, text=True
    )
    assert all(name in help_output.stdout for name in ("demo", "preflight", "run"))
    assert "export" not in help_output.stdout
    out = tmp_path / "first-demo"
    result = subprocess.run(
        [*command, "demo", "--out", str(out)],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "SOFTWARE_FIXTURE_ONLY" in result.stdout and "NOT_EVALUATED" in result.stdout
    assert {p.name for p in (out / "inputs").iterdir()} == {"observations.json", "truth.json"}
    assert (out / "diagnostics/association_outcomes.json").is_file()
    manifest = json.loads((out / "diagnostics/benchmark_manifest.json").read_bytes())
    assert manifest["evidence_type"] == "SOFTWARE_FIXTURE_ONLY"
    assert manifest["authentic_comparison"] == "NOT_EVALUATED"
