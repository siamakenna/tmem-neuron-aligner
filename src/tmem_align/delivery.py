"""Publish and verify local, relocatable evidence folders."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil


MANIFEST = "EVIDENCE_MANIFEST.json"
ENTRYPOINT = "START_HERE.html"
PLAN_SCHEMA = "tmem.evidence_plan.v1"
EVIDENCE_SCHEMA = "tmem.evidence_bundle.v1"
SHA256 = re.compile(r"[a-f0-9]{64}\Z")


def file_record(path):
    """Return the size and SHA-256 of a stable, regular local file."""
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected regular file: {path}")
    before = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    after = path.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns
    ):
        raise ValueError(f"File changed during verification: {path}")
    return {"size_bytes": after.st_size, "sha256": digest.hexdigest()}


def write_json(path, data):
    """Write a new strict JSON record."""
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError(f"Invalid evidence path: {value!r}")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or path.as_posix() != value:
        raise ValueError(f"Noncanonical evidence path: {value}")
    if value in {".", MANIFEST, "FAILED.json"}:
        raise ValueError(f"Reserved evidence path: {value}")
    return path


def _index(rows):
    indexed = {}
    casefolded = set()
    directories = {}
    for row in rows:
        path = _relative(row["path"]).as_posix()
        if path.casefold() in casefolded:
            raise ValueError(f"Duplicate evidence path: {path}")
        if type(row["size_bytes"]) is not int or row["size_bytes"] < 0:
            raise ValueError(f"Invalid size for {path}")
        if not isinstance(row["sha256"], str) or not SHA256.fullmatch(row["sha256"]):
            raise ValueError(f"Invalid SHA-256 for {path}")
        source_id = row.get("source_id")
        if not isinstance(source_id, str) or not source_id.strip():
            raise ValueError(f"Missing source ID for {path}")
        indexed[path] = {key: row[key] for key in ("path", "size_bytes", "sha256", "source_id")}
        casefolded.add(path.casefold())
    if ENTRYPOINT not in indexed:
        raise ValueError(f"Evidence requires {ENTRYPOINT}")
    for path in indexed:
        for parent in PurePosixPath(path).parents:
            name = parent.as_posix()
            folded = name.casefold()
            if folded in casefolded:
                raise ValueError(f"Evidence file is also a directory: {path}")
            if directories.setdefault(folded, name) != name:
                raise ValueError(f"Inconsistent case in evidence directory: {name}")
    return indexed


def _files(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"Expected evidence directory: {root}")
    files = {}
    for item in root.rglob("*"):
        relative = item.relative_to(root).as_posix()
        if item.is_symlink() or not (item.is_file() or item.is_dir()):
            raise ValueError(f"Linked or special evidence file: {relative}")
        if item.is_file() and relative != MANIFEST:
            files[relative] = item
    return files


def seal_generated(root, source_id, *, metadata):
    """Bind an already generated viewer without copying its stage files."""
    root = Path(root)
    files = [{"path": path, "source_id": source_id, **file_record(item)}
             for path, item in sorted(_files(root).items())]
    _index(files)
    manifest = {"schema": EVIDENCE_SCHEMA, "entrypoint": ENTRYPOINT, "files": files,
                "metadata": metadata}
    write_json(root / MANIFEST, manifest)
    return manifest


def verify_evidence(root):
    """Verify inventory and file hashes, including same-size substitutions."""
    root = Path(root)
    actual = _files(root)
    path = root / MANIFEST
    if not path.is_file():
        raise ValueError(f"Missing {MANIFEST}; the run is incomplete")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema") != EVIDENCE_SCHEMA or manifest.get("entrypoint") != ENTRYPOINT:
        raise ValueError("Unsupported evidence manifest")
    expected = _index(manifest["files"])
    if set(actual) != set(expected):
        missing = ", ".join(sorted(set(expected) - set(actual)))
        extra = ", ".join(sorted(set(actual) - set(expected)))
        raise ValueError(f"Evidence inventory differs. Missing [{missing}]. Extra [{extra}].")
    for name, item in actual.items():
        record = file_record(item)
        if any(record[key] != expected[name][key] for key in record):
            raise ValueError(f"Evidence size or SHA-256 differs: {name}")
    return manifest


def package_evidence(plan, out, *, resume=False):
    """Copy only approved, byte-pinned assets and produce a relative manifest."""
    plan, out = Path(plan), Path(out)
    declaration = json.loads(plan.read_text(encoding="utf-8"))
    if declaration.get("schema") != PLAN_SCHEMA or declaration.get("entrypoint") != ENTRYPOINT:
        raise ValueError("Unsupported evidence plan")
    rows = declaration["files"]
    expected = _index(rows)
    sources = {}
    for row in rows:
        source = Path(row["source"])
        if not source.is_absolute():
            source = plan.parent / source
        record = file_record(source)
        if any(record[key] != row[key] for key in record):
            raise ValueError(f"Plan source size or SHA-256 differs: {row['path']}")
        sources[row["path"]] = source
    if resume and out.exists():
        manifest = verify_evidence(out)
        if _index(manifest["files"]) != expected:
            raise ValueError("Existing evidence has a different file plan")
        return manifest
    out.mkdir(exist_ok=False)
    try:
        for name, source in sorted(sources.items()):
            target = out / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open("rb") as reader, target.open("xb") as writer:
                shutil.copyfileobj(reader, writer)
            record = file_record(target)
            if any(record[key] != expected[name][key] for key in record):
                raise ValueError(f"Copied evidence hash differs: {name}")
        manifest = {"schema": EVIDENCE_SCHEMA, "entrypoint": ENTRYPOINT,
                    "files": list(expected.values()), "metadata": {"kind": "curated_evidence"}}
        if set(_files(out)) != set(expected):
            raise ValueError("Evidence inventory changed during publication")
        write_json(out / MANIFEST, manifest)
    except (Exception, KeyboardInterrupt) as exc:
        write_json(out / "FAILED.json", {"error": str(exc), "complete": False})
        raise
    return manifest
