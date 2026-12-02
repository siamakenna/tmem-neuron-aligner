#!/usr/bin/env python3
"""Trace original ND2 tiles through detector IC and explicit whole-well assembly.

No P=0 default, inferred grid, adopted old anchors, or accepted phenotype export.
Geometry and detector correction inputs must be supplied with source evidence.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tmem_align.well_intake import CHANNELS, DAYS, digest, validate_manifest, validate_nd2_metadata


def write_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def run_command(name, arguments, out):
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src") + os.pathsep + str(ROOT / "scripts"),
               PYTHONDONTWRITEBYTECODE="1", MPLBACKEND="Agg")
    with (out / (name + ".log")).open("w") as handle:
        result = subprocess.run(arguments, cwd=ROOT, env=env, stdout=handle, stderr=subprocess.STDOUT, check=False)
    if result.returncode:
        raise RuntimeError(f"{name} failed; inspect {out / (name + '.log')}")


def execute(plan, out):
    from tmem_align.well_workflows.original_nd2 import execute as execute_well

    scripts = {"assemble": "assemble_tmem_well.py", "registration": "register_tmem_well.py"}

    def run_stage(name, module, arguments, directory):
        run_command(name, [sys.executable, str(ROOT / "scripts" / scripts[module]), *arguments], directory)

    return execute_well(plan, out, run_stage)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args(argv)
    out = args.out.expanduser().resolve()
    out.mkdir(parents=True, exist_ok=False)
    status = dict(status="validating", original_nd2_used=False, real_accepted_ids=[],
                  independent_whole_well_validation=False, scientific_inference_ready=False)
    try:
        manifest_path = args.manifest.expanduser().resolve()
        manifest_bytes = manifest_path.read_bytes()
        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
        plan = validate_manifest(json.loads(manifest_bytes), manifest_path.parent)
        write_json(out / "resolved_manifest.json", plan)
        before = dict(plan["input_sha256"])
        code_paths = sorted((ROOT / "src").rglob("*.py")) + [Path(__file__).resolve(),
            ROOT / "scripts/assemble_tmem_well.py", ROOT / "scripts/register_tmem_well.py",
            ROOT / "scripts/run_260213_longitudinal_pilot.py"]
        code = {str(p.relative_to(ROOT)): digest(p) for p in code_paths}
        write_json(out / "input_and_code_provenance.json", dict(manifest_sha256=manifest_sha,
            inputs=before, code_sha256=code, source_kind="original ND2, not registered TIFF"))
        if args.validate_only:
            status.update(status="contract_and_input_hashes_validated", nd2_metadata_reader_status="not_executed",
                          preprocessing_status="not_executed", registration_status="not_executed")
        else:
            status.update(execute(plan, out))
            if before != {p: digest(p) for p in before} or code != {str(p.relative_to(ROOT)): digest(p) for p in code_paths}:
                raise RuntimeError("Input or code changed during execution; all outputs require rejection")
        if digest(manifest_path) != manifest_sha:
            raise RuntimeError("Manifest changed during execution; outputs require rejection")
        (out / "NEXT_STEPS.md").write_text("# Original ND2 well run\n\n"
            "Read RUN_STATUS.json and the actual traces before claiming completion.\n"
            "Fresh tracking/segmentation must use the newly assembled/registered coordinate system.\n"
            "Old atlas anchors are invalid in this coordinate frame. No biological review or export was approved.\n"
            "Generate image flowcharts from the recorded ND2 preprocessing and whole-well stages; label unavailable downstream stages explicitly.\n")
        write_json(out / "RUN_STATUS.json", status)
        print("TMEM_ORIGINAL_ND2_STATUS=" + status["status"])
        return 0
    except Exception as error:
        status.update(status="blocked_or_failed", error=str(error), traceback=traceback.format_exc())
        write_json(out / "RUN_STATUS.json", status)
        print("STOP: " + str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
