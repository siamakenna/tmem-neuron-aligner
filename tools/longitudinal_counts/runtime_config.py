"""Portable runtime guards for the opt-in public-fork tools; no model download."""

import hashlib
import json
import re
from pathlib import Path

HISTORICAL_PROFILE = "fork-13day-scale2-day6"


def require_historical_profile(parser):
    parser.add_argument(
        "--profile", choices=[HISTORICAL_PROFILE], required=True,
        help="Explicitly opt into the public fork experiment (not the NIH visit workflow)",
    )


def read_model_config(path):
    """Verify an explicitly configured existing checkpoint without importing Cellpose."""
    path = Path(path).resolve()
    config = json.loads(path.read_text())
    if not isinstance(config, dict) or set(config) != {"weights_path", "weights_sha256"}:
        raise ValueError("Model config requires exactly weights_path and weights_sha256")
    digest = config["weights_sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("weights_sha256 must be a lowercase SHA256 hex digest")
    if not isinstance(config["weights_path"], str) or not config["weights_path"]:
        raise ValueError("weights_path must name an existing local checkpoint")
    weights = Path(config["weights_path"]).expanduser()
    if not weights.is_absolute():
        weights = path.parent / weights
    weights = weights.resolve(strict=True)
    if not weights.is_file():
        raise ValueError("weights_path must be a file")
    checksum = hashlib.sha256()
    with weights.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
    if checksum.hexdigest() != digest:
        raise ValueError("Checkpoint SHA256 mismatch")
    return config, weights
