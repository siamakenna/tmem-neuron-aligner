"""GENERATED filesystem lock probe for a proposed durable-queue run-root location.

Run only inside an approved allocated job, on the exact storage path intended for
queue run roots. Local runs describe only the local filesystem. The probe writes a
new private subdirectory, opens no scientific data, contacts no scheduler and makes
no network calls.

    python -m tools.durable_queue.fs_lock_probe --target /approved/run-root-parent --out PROBE.json

Pass criteria (all required):
  A  one process, two descriptors: second exclusive flock is refused (per-descriptor locks).
  B  two processes: holder keeps its lock after opening/closing a second descriptor.
  C  queue level: a second executor gets QueueBusy while the first runs; one attempt total.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time

HOLD_SECONDS = 6


def _try_lock(path: Path) -> tuple[int, bool]:
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return descriptor, True
    except BlockingIOError:
        return descriptor, False


def _filesystem(path: Path) -> dict:
    """Best-effort mount description from /proc/self/mounts (Linux); never authoritative."""
    best = {"mount_point": None, "fs_type": "UNKNOWN", "options": None}
    try:
        real = os.path.realpath(path)
        for line in Path("/proc/self/mounts").read_text().splitlines():
            fields = line.split()
            mount = fields[1].replace("\\040", " ")
            if (real == mount or real.startswith(mount.rstrip("/") + "/")) and len(mount) >= len(best["mount_point"] or ""):
                best = {"mount_point": mount, "fs_type": fields[2], "options": fields[3]}
    except OSError:
        pass
    return best


def probe_a(directory: Path) -> dict:
    lock = directory / "probe-a.lock"
    first, first_ok = _try_lock(lock)
    second, second_ok = _try_lock(lock)
    os.close(second)
    os.close(first)
    return {"first_lock_acquired": first_ok, "second_descriptor_lock_refused": first_ok and not second_ok,
            "pass": first_ok and not second_ok}


def _holder(lock: str, ready: str, release: str) -> int:
    """Child role for probe B: hold the lock, then open and close a second descriptor."""
    descriptor, acquired = _try_lock(Path(lock))
    if not acquired:
        return 3
    Path(ready).write_text("locked")
    deadline = time.monotonic() + HOLD_SECONDS
    while not Path(release).exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    second, _ = _try_lock(Path(lock))   # same process: must not disturb the first claim
    os.close(second)
    Path(ready).write_text("second-descriptor-closed")
    deadline = time.monotonic() + HOLD_SECONDS
    while Path(release).read_text() != "release" and time.monotonic() < deadline:
        time.sleep(0.05)
    os.close(descriptor)
    return 0


def probe_b(directory: Path) -> dict:
    lock, ready, release = directory / "probe-b.lock", directory / "probe-b.ready", directory / "probe-b.release"
    child = subprocess.Popen([sys.executable, "-I", __file__, "--holder", str(lock), str(ready), str(release)],
                             stdin=subprocess.DEVNULL)
    result = {"pass": False}
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        descriptor, acquired = _try_lock(lock)
        result["refused_while_held"] = not acquired
        os.close(descriptor)
        release.write_text("probe-second-descriptor")
        deadline = time.monotonic() + 5
        while ready.read_text() != "second-descriptor-closed" and time.monotonic() < deadline:
            time.sleep(0.05)
        descriptor, acquired = _try_lock(lock)
        result["refused_after_holder_closed_second_descriptor"] = not acquired
        os.close(descriptor)
        release.write_text("release")
        result["holder_exit"] = child.wait(timeout=HOLD_SECONDS + 5)
        descriptor, acquired = _try_lock(lock)
        result["acquired_after_release"] = acquired
        os.close(descriptor)
        result["pass"] = (result["refused_while_held"] and result["refused_after_holder_closed_second_descriptor"]
                          and result["acquired_after_release"] and result["holder_exit"] == 0)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    return result


def probe_c(directory: Path, repo: Path) -> dict:
    source = directory / "queue-source"
    source.mkdir()
    worker = source / "worker.py"
    worker.write_text("import time\nfrom pathlib import Path\nPath('started').write_text('GENERATED')\ntime.sleep(4)\nPath('out.txt').write_text('GENERATED')\n")
    manifest = {"schema_version": 1, "queue_id": "generated-fs-probe", "source_root": str(source),
                "budget_seconds": 60, "max_tasks": 1,
                "inputs": [{"path": "worker.py", "sha256": hashlib.sha256(worker.read_bytes()).hexdigest()}],
                "tasks": [{"id": "probe", "kind": "fixture", "state": "READY", "dependencies": [], "cwd": ".",
                           "command": [sys.executable, "worker.py"],
                           "acceptance_commands": [[sys.executable, "-c", "from pathlib import Path; assert Path('out.txt').read_text() == 'GENERATED'"]],
                           "outputs": ["out.txt"], "timeout_seconds": 30}]}
    manifest_path = directory / "probe-manifest.json"
    manifest_path.write_text(json.dumps(manifest))
    run_root = directory / "queue-run"
    command = [sys.executable, "-m", "tools.durable_queue.queue"]
    first = subprocess.Popen(command + ["run", str(manifest_path), str(run_root), "probe", "--execute"],
                             cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 10
    while not (source / "started").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    second = subprocess.run(command + ["run", str(manifest_path), str(run_root), "probe", "--execute"],
                            cwd=repo, capture_output=True, text=True, timeout=30)
    status = subprocess.run(command + ["status", str(manifest_path), str(run_root)],
                            cwd=repo, capture_output=True, text=True, timeout=30)
    first_out, _ = first.communicate(timeout=60)
    claim_active = None
    try:
        claim_active = json.loads(status.stdout).get("claim_active")
    except ValueError:
        pass
    final = json.loads(subprocess.run(command + ["status", str(manifest_path), str(run_root)], cwd=repo,
                                      capture_output=True, text=True, timeout=30).stdout)
    attempts = len(final["tasks"]["probe"]["attempts"])
    result = {"second_executor_exit": second.returncode, "second_executor_busy": "Another executor" in second.stderr,
              "status_claim_active_during_run": claim_active, "first_executor_exit": first.returncode,
              "final_status": final["tasks"]["probe"]["status"], "attempts": attempts}
    result["pass"] = (result["second_executor_exit"] == 2 and result["second_executor_busy"]
                      and claim_active is True and first.returncode == 0
                      and result["final_status"] == "SUCCEEDED" and attempts == 1)
    return result


def main(argv=None) -> int:
    if argv is None and len(sys.argv) == 5 and sys.argv[1] == "--holder":
        return _holder(*sys.argv[2:5])
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", required=True, help="Existing directory on the storage intended for queue run roots")
    parser.add_argument("--out", required=True, help="New receipt path (never overwritten)")
    args = parser.parse_args(argv)
    target, out = Path(args.target).absolute(), Path(args.out).absolute()
    if not target.is_dir():
        raise SystemExit("Target directory must already exist")
    repo = Path(__file__).resolve().parents[2]
    directory = Path(tempfile.mkdtemp(prefix="tmem-fs-lock-probe-", dir=target))
    receipt = {"schema": "tmem.fs_lock_probe.v1", "scope": "GENERATED_SOFTWARE_PROBE", "target": str(target),
               "probe_directory": str(directory), "filesystem": _filesystem(directory),
               "platform": platform.platform(), "python": sys.version.split()[0],
               "slurm_job_id": os.environ.get("SLURM_JOB_ID"), "hostname_recorded": False}
    for name, function in (("A_single_process_two_descriptors", lambda: probe_a(directory)),
                           ("B_two_process_close_semantics", lambda: probe_b(directory)),
                           ("C_queue_level_two_executors", lambda: probe_c(directory, repo))):
        try:
            receipt[name] = function()
        except Exception as exc:  # recorded, never retried
            receipt[name] = {"pass": False, "error": f"{type(exc).__name__}: {exc}"}
    receipt["verdict"] = ("SUITABLE_FOR_FLOCK_RUN_ROOTS" if all(receipt[k]["pass"] for k in receipt if k[:2] in {"A_", "B_", "C_"})
                          else "UNSUITABLE_STOP_PILOT")
    with out.open("x") as stream:
        json.dump(receipt, stream, indent=2, sort_keys=True)
        stream.write("\n")
    print(json.dumps({"verdict": receipt["verdict"], "out": str(out)}, indent=2))
    return 0 if receipt["verdict"] == "SUITABLE_FOR_FLOCK_RUN_ROOTS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
