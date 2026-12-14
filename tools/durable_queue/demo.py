"""A tiny GENERATED queue fixture; never opens acquisitions or loads a model."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def _load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def measure(output):
    import numpy as np
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    if (output / "MEASUREMENTS.json").exists() or (output / "arrays.npz").exists():
        raise ValueError("Use queue resume; do not overwrite an existing fixture result")
    labels = np.array([[0, 1, 1], [2, 2, 0]], dtype=np.uint16)
    green = np.array([[3, 10, 14], [20, 28, 5]], dtype=np.uint16)
    valid = np.ones(labels.shape, dtype=bool)
    archive = _load("queue_array_archive", "src/tmem_align/analysis/array_archive.py")
    nuclear = _load("queue_nuclear_signal", "src/tmem_align/analysis/nuclear_signal.py")
    archive.save_array_archive(output / "arrays.npz", green=green, labels=labels, valid=valid)
    result = {"scope": "GENERATED_SOFTWARE_FIXTURE", "biological_evidence": False,
              "measurements": nuclear.quantify_nuclear_mng(green, labels, valid, scale=1)}
    (output / "MEASUREMENTS.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")


def verify(output):
    import numpy as np
    output = Path(output)
    result = json.loads((output / "MEASUREMENTS.json").read_text())
    assert result["scope"] == "GENERATED_SOFTWARE_FIXTURE" and result["biological_evidence"] is False
    with np.load(output / "arrays.npz", allow_pickle=False) as saved:
        assert saved["green"].dtype == np.uint16 and saved["labels"].dtype == np.uint16
        np.testing.assert_array_equal(saved["green"], [[3, 10, 14], [20, 28, 5]])
        np.testing.assert_array_equal(saved["labels"], [[0, 1, 1], [2, 2, 0]])
        assert saved["valid"].all()
    values = result["measurements"]
    assert values["mng_nuclei_count_check"] == 2
    assert values["mng_mean_per_nucleus_raw"] == 18
    assert values["mng_integrated_nuclear_raw"] == 72
    assert values["nuclear_pixels_original"] == 4


def prepare(workspace):
    workspace = Path(workspace).resolve()
    if not workspace.is_relative_to(ROOT / ".tmem-work"):
        raise ValueError("Generated fixture workspace must be under repository/.tmem-work/")
    workspace.mkdir(parents=True, exist_ok=True)
    output = (workspace / "output").relative_to(ROOT).as_posix()
    files = ["tools/durable_queue/demo.py", "tools/durable_queue/queue.py", "tools/durable_queue/__init__.py",
             "src/tmem_align/analysis/array_archive.py", "src/tmem_align/analysis/nuclear_signal.py"]
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    manifest = {"schema_version": 1, "queue_id": "generated-source-integration",
                "description": "GENERATED software fixture; no microscopy or biological claims",
                "source_root": str(ROOT), "source_revision": revision, "budget_seconds": 120,
                "max_tasks": 1, "inputs": [{"path": f, "sha256": hashlib.sha256((ROOT/f).read_bytes()).hexdigest()} for f in files],
                "tasks": [{"id": "generated-measurement", "kind": "fixture", "state": "READY", "dependencies": [],
                           "command": [sys.executable, "-m", "tools.durable_queue.demo", "measure", output],
                           "acceptance_commands": [[sys.executable, "-m", "tools.durable_queue.demo", "verify", output]],
                           "cwd": ".", "timeout_seconds": 60, "max_attempts": 1, "retry_on": [],
                           "outputs": [output+"/MEASUREMENTS.json", output+"/arrays.npz"]}]}
    path = workspace / "MANIFEST.json"
    data = json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    if path.exists() and path.read_text() != data:
        raise ValueError("Existing fixture manifest changed; choose a new workspace")
    if not path.exists():
        with path.open("x") as stream:
            stream.write(data)
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["prepare", "measure", "verify"])
    parser.add_argument("path")
    args = parser.parse_args(argv)
    if args.operation == "prepare":
        print(prepare(args.path))
    elif args.operation == "measure":
        measure(args.path)
    else:
        verify(args.path)


if __name__ == "__main__":
    main()
