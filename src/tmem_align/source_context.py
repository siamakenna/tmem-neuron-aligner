"""Explicit, byte-pinned reference source for installed diagnostic commands."""

import hashlib
import os
import stat
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
_ROOT = ContextVar("tmem_reference_source", default=None)
PINNED = {
    "tools/full_dataset_v2/full_dataset.py": "6030ae19f0f984ef4fff922cb71893eda1eb1366d72b53e5c241589741b138e9",
    "tools/full_dataset_v2/project_adapter.py": "155a11b474558d1cd723bca2797afeb13dd6982452d1d9c1a0880e6a0d6e4138",
    "scripts/run_260213_longitudinal_pilot.py": "66e3f0d3c4b1ab84cdeb9bc19c60ffd578a332a5ed0cf585054daa2a4cc5e74b",
    "src/tmem_align/register.py": "b4516582de1ce3304af7643c36cb90133b3747135e25e65f1d9420d88890922b",
    "src/tmem_align/registration_qc.py": "913939e64f8dffda35adfb012f83f3ab6ae2efe83082a5e3042b6411ead4fff5",
    "src/tmem_align/preprocess.py": "0298015bb12974a845d135dd7365370df1f109d6f2d6d1d6d8c22ccc6bcd5c59",
    "src/tmem_align/audit_v1/plate_preflight.py": "02e5cfde2dfa55dc2fe0e041362f16ee1ef74c5d6d01d99a2b0fd9cae396412d",
    "scripts/make_soma_anchored_bbox_movies_v2.py": "1c9c8bd3c65b5f4cf7f15cfcc4949a1801fc560a0c98b86e40733ccbfb901791",
    "scripts/run_phase6_tracking.py": "b389cf38e056afb83b9062a06c9775665e0c171d32d4036e652cd5dfee7b1fc8",
    "configs/unified_tmem_frozen.json": "2c8098a92b87442df5d1778be93b915e0f8dd0184b2fd58343afc81c8809699c",
}


class SourceReferenceError(ValueError):
    """An actionable error deliberately not containing file names from inputs."""


def _plain(path):
    value = Path(path).absolute()
    if ".." in value.parts or any(item.is_symlink() for item in (value, *value.parents)):
        raise SourceReferenceError("Use a plain reference checkout without symbolic links.")
    return value


def source_root(*, required=True):
    root = _ROOT.get()
    if root is None and PACKAGE.parent.name == "src":
        candidate = PACKAGE.parent.parent
        project_file = candidate / "pyproject.toml"
        if project_file.is_file() and not project_file.is_symlink():
            root = candidate
    if root is None and required:
        raise SourceReferenceError("Supply --source-root pointing to the verified source checkout.")
    return root


@contextmanager
def reference_source(root):
    if root is not None:
        root = _plain(root)
        if not root.is_dir():
            raise SourceReferenceError("Use a verified local directory for --source-root.")
    token = _ROOT.set(root)
    try:
        yield
    finally:
        _ROOT.reset(token)


def reference_path(relative):
    """Locate checked topology; callers that bind evidence must verify file bytes."""
    return _plain(source_root() / relative)


def frozen_source_bytes(relative):
    expected = PINNED[relative]
    path = reference_path(relative)
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as data:
            info = os.fstat(data.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
                raise SourceReferenceError("Frozen reference is not a bounded regular file.")
            value = data.read(1024 * 1024 + 1)
    except OSError:
        raise SourceReferenceError("Verified frozen reference files are missing or unreadable.") from None
    if hashlib.sha256(value).hexdigest() != expected:
        raise SourceReferenceError("Frozen reference bytes do not match the supported source.")
    return value
