import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "biowulf_synthetic", ROOT / "scripts/run_biowulf_synthetic.py"
)
JOB = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(JOB)
COMMIT = "a" * 40


def make_profile(tmp_path, **updates):
    raw = json.loads((ROOT / "configs/biowulf_tracking_synthetic.example.json").read_text())
    raw.update(updates)
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(raw))
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    "updates",
    [
        {"evidence_type": "AUTHENTIC_SOURCE_METADATA"},
        {"source_path": "never-follow.this"},
        {"experimental_affine": False},
        {"experimental_affine": 1},
        {"split": "development"},
    ],
)
def test_profile_refuses_unsafe_modes_before_checkout(tmp_path, monkeypatch, updates):
    path, digest = make_profile(tmp_path, **updates)
    monkeypatch.setattr(JOB, "checkout_commit", lambda _: pytest.fail("Checkout accessed"))
    out = tmp_path / "output"
    with pytest.raises(ValueError, match="synthetic profile"):
        JOB.run("benchmark", out, tmp_path / "scratch", COMMIT, path, digest)
    assert not out.exists()


def test_profile_requires_exact_hash(tmp_path):
    path, digest = make_profile(tmp_path)
    assert JOB.checked_profile("benchmark", path, digest) == digest
    with pytest.raises(ValueError, match="SHA-256"):
        JOB.checked_profile("benchmark", path, "0" * 64)
    with pytest.raises(ValueError, match="no external"):
        JOB.checked_profile("smoke", path, digest)


def test_smoke_checkpoints_and_never_overwrites_tampered_output(tmp_path, monkeypatch):
    monkeypatch.setattr(JOB, "checkout_commit", lambda expected: expected)
    scratch, out = tmp_path / "scratch", tmp_path / "output"
    scratch.mkdir()
    assert JOB.run("smoke", out, scratch, COMMIT) == "VERIFIED_COMPLETE"
    receipt = json.loads((out / JOB.RECEIPT).read_text())
    assert receipt["authentic_comparison"] == "NOT_EVALUATED"
    assert set(receipt["artifacts"]) == JOB.layout("smoke")
    monkeypatch.setattr(JOB, "produce", lambda *_: pytest.fail("Recomputed checkpoint"))
    assert JOB.run("smoke", out, scratch, COMMIT) == "VERIFIED_REUSE"
    corrupted = out / "inputs/observations.json"
    corrupted.write_text("changed")
    with pytest.raises(ValueError, match="hash mismatch"):
        JOB.run("smoke", out, scratch, COMMIT)
    assert corrupted.read_text() == "changed"


@pytest.mark.parametrize("kind", ["partial", "symlink", "inside_scratch"])
def test_bad_output_never_recomputed(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(JOB, "checkout_commit", lambda expected: expected)
    monkeypatch.setattr(JOB, "produce", lambda *_: pytest.fail("Invalid output was accepted"))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    out = tmp_path / "output"
    if kind == "partial":
        out.mkdir()
        with pytest.raises(FileNotFoundError):
            JOB.run("smoke", out, scratch, COMMIT)
    elif kind == "symlink":
        out.symlink_to(scratch, target_is_directory=True)
        with pytest.raises(ValueError, match="Unsafe"):
            JOB.run("smoke", out, scratch, COMMIT)
    else:
        with pytest.raises(ValueError, match="separate"):
            JOB.run("smoke", scratch / "results", scratch, COMMIT)


@pytest.mark.parametrize("name", ["biowulf_smoke.sbatch", "biowulf_tracking_benchmark.sbatch"])
def test_batch_syntax_and_refusal_outside_slurm(name):
    path = ROOT / "scripts" / name
    assert os.access(path, os.X_OK)
    subprocess.run(["bash", "-n", str(path)], check=True)
    env = dict(os.environ)
    env.pop("SLURM_JOB_ID", None)
    result = subprocess.run(
        ["bash", str(path)], check=False, env=env, capture_output=True, text=True
    )
    assert result.returncode == 2
    assert "Submit this job with sbatch" in result.stderr
