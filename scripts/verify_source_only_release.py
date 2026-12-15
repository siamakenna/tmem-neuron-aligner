"""Check an independently reviewed allowlist against Git's staged source blobs."""

import argparse
import hashlib
import os
import re
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath

MAX_MANIFEST = 64 * 1024
MAX_BLOB = 256 * 1024
SOURCE_SUFFIXES = frozenset(
    {
        ".py",
        ".md",
        ".rst",
        ".txt",
        ".toml",
        ".ini",
        ".cfg",
        ".sh",
        ".bash",
        ".yaml",
        ".yml",
        ".html",
        ".css",
        ".js",
        ".mjs",
        ".ts",
        ".sbatch",
    },
)
SOURCE_NAMES = frozenset({".gitignore", ".gitattributes", ".editorconfig", "LICENSE", "Makefile"})
PRIVATE_COMPONENTS = frozenset(
    {
        ".git",
        "data",
        "inputs",
        "output",
        "outputs",
        "reports",
        "results",
        "figures",
        "private",
        "raw",
        "measurements",
        "credentials",
        "secrets",
        "config.env",
        ".env",
        "venv",
    },
)
CONFIG_JSON = frozenset({"configs/unified_tmem_frozen.json"})
SAFE_PART = re.compile(r"[A-Za-z0-9_.-]+")
ALLOW_ROW = re.compile(r"([a-f0-9]{64})  ([^\s]+)")
INDEX_HEADER = re.compile(rb"(100644|100755) ([a-f0-9]{40}|[a-f0-9]{64}) 0")
CREDENTIAL = re.compile(
    rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----"
    rb"|\bgh[pousr]_[a-zA-Z0-9_]{20,}\b|\bgithub_pat_[a-zA-Z0-9_]{24,}\b"
    rb"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"
    rb"|https?://[^\s/:@<>]+:[^\s/@<>]+@[^\s/<>]+",
)
PERSONAL_LOCATOR = re.compile(
    rb"/(?:Users|home)/(?!example\b|user\b|username\b|yourname\b|runner\b)[a-zA-Z][\w.-]*"
    rb"|/Volumes/[\w.-]+|/vf/users/[a-zA-Z][\w.-]*",
)


class ReleaseError(Exception):
    """A safe error message for the release operator."""


def _safe_path(name):
    parts = name.split("/")
    if not all(SAFE_PART.fullmatch(part) and part not in (".", "..") for part in parts):
        raise ReleaseError("Require canonical, repository-relative source paths.")
    if CREDENTIAL.search(name.encode("ascii")):
        raise ReleaseError("Credential-like path rejected.")
    return PurePosixPath(name)


def _manifest(path):
    try:
        initial = path.lstat()
        if not stat.S_ISREG(initial.st_mode) or initial.st_size > MAX_MANIFEST:
            raise ReleaseError("Use a bounded regular allowlist file, not a link or device.")
        flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(initial, opened):
                raise ReleaseError("Allowlist changed while opening it.")
            raw = stream.read(MAX_MANIFEST + 1)
        if not raw or len(raw) > MAX_MANIFEST or b"\0" in raw:
            raise ReleaseError("Require a nonempty UTF-8 allowlist within 64 KiB.")
        content = raw.decode("utf-8")
    except (OSError, UnicodeError):
        raise ReleaseError("Could not read a regular UTF-8 allowlist file.") from None

    approved = {}
    for line in content.removesuffix("\n").split("\n"):
        match = ALLOW_ROW.fullmatch(line)
        if not match:
            raise ReleaseError(
                "Expected allowlist rows: lowercase SHA-256, two spaces, source path."
            )
        digest, name = match.groups()
        _safe_path(name)
        if name in approved:
            raise ReleaseError(f"Duplicate allowlist path: {name}")
        approved[name] = digest
    return approved


def _git(*args, cwd=None):
    env = os.environ | {
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
    }
    try:
        return subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "--literal-pathspecs", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
            env=env,
        ).stdout
    except (OSError, subprocess.CalledProcessError, ValueError):
        raise ReleaseError("Git could not inspect a repository with an established HEAD.") from None


def _records(raw):
    if not raw:
        return []
    if not raw.endswith(b"\0"):
        raise ReleaseError("Invalid Git index response.")
    return raw[:-1].split(b"\0")


def _changed_paths(root):
    entries = _records(
        _git(
            "diff",
            "--cached",
            "--name-status",
            "-z",
            "--no-renames",
            "--no-ext-diff",
            "HEAD",
            "--",
            cwd=root,
        ),
    )
    if len(entries) % 2:
        raise ReleaseError("Invalid staged-change metadata.")
    names = set()
    for status, raw_name in zip(entries[::2], entries[1::2], strict=True):
        if status not in (b"A", b"M"):
            raise ReleaseError("Only staged source additions or modifications are supported.")
        try:
            name = raw_name.decode("ascii")
        except UnicodeError:
            raise ReleaseError("Unsupported staged source path.") from None
        _safe_path(name)
        if name in names:
            raise ReleaseError("Duplicate staged path.")
        names.add(name)
    if not names:
        raise ReleaseError("No staged changes to verify.")
    return names


def _source_path(name):
    path = _safe_path(name)
    parts = tuple(part.lower() for part in path.parts)
    if any(
        part in PRIVATE_COMPONENTS or part.startswith((".venv", "private-", "private_", ".env."))
        for part in parts
    ):
        raise ReleaseError(f"Private or generated path is not release source: {name}")
    if path.suffix in SOURCE_SUFFIXES or path.name in SOURCE_NAMES:
        return
    if path.suffix == ".json" and (
        name in CONFIG_JSON
        or (parts[0] == "configs" and path.name.endswith((".example.json", ".template.json")))
        or parts[:2] == ("src", "tmem_align")
        and path.name.endswith(".schema.json")
    ):
        return
    if path.suffix in (".json", ".csv") and (
        parts[:2] in (("tests", "fixtures"), ("docs", "examples"))
    ):
        return
    raise ReleaseError(f"Unsupported source type or namespace: {name}")


def _staged_blobs(root, names):
    entries = _records(_git("ls-files", "--stage", "-z", "--", *sorted(names), cwd=root))
    blobs = {}
    for row in entries:
        header, separator, raw_name = row.partition(b"\t")
        if not separator:
            raise ReleaseError("Invalid staged Git entry.")
        try:
            name = raw_name.decode("ascii")
        except UnicodeError:
            raise ReleaseError("Unsupported staged source path.") from None
        _safe_path(name)
        match = INDEX_HEADER.fullmatch(header)
        if name not in names or name in blobs or not match:
            raise ReleaseError(f"Not a stage-zero regular Git blob: {name}")
        blobs[name] = match[2].decode("ascii")
    if names != blobs.keys():
        raise ReleaseError("Stage-zero index paths differ from the staged change set.")
    return blobs


def _check_blob(root, name, oid, expected):
    size = _git("cat-file", "-s", oid, cwd=root).rstrip(b"\n")
    if not size.isdigit() or len(size) > 9 or int(size) > MAX_BLOB:
        raise ReleaseError(f"Staged blob exceeds the 256 KiB source limit: {name}")
    raw = _git("cat-file", "blob", oid, cwd=root)
    if len(raw) != int(size) or b"\0" in raw:
        raise ReleaseError(f"Invalid or binary staged blob: {name}")
    try:
        raw.decode("utf-8")
    except UnicodeError:
        raise ReleaseError(f"Staged blob is not UTF-8: {name}") from None
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ReleaseError(f"Staged SHA-256 differs from allowlist: {name}")
    if CREDENTIAL.search(raw):
        raise ReleaseError(f"Credential-like text in staged source: {name}")
    if PERSONAL_LOCATOR.search(raw):
        raise ReleaseError(f"Personal machine locator in staged source: {name}")


def verify(allowlist):
    approved = _manifest(allowlist)
    root = os.fsdecode(_git("rev-parse", "--show-toplevel").removesuffix(b"\n"))
    if not root or not os.path.isabs(root):
        raise ReleaseError("Could not identify a repository root.")
    names = _changed_paths(root)
    if names != approved.keys():
        raise ReleaseError(
            f"Staged paths differ from allowlist: {len(names - approved.keys())} unlisted, "
            f"{len(approved.keys() - names)} unstaged.",
        )
    for name in sorted(names):
        _source_path(name)
    for name, oid in _staged_blobs(root, names).items():
        _check_blob(root, name, oid, approved[name])
    return len(names)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--allowlist", required=True, type=Path, help="Independently reviewed SHA-256 rows"
    )
    args = parser.parse_args()
    try:
        count = verify(args.allowlist)
    except ReleaseError as exc:
        print(f"Source-only release refused: {exc}", file=sys.stderr)
        return 1
    print(f"Verified {count} staged source path(s) against the reviewed allowlist.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
