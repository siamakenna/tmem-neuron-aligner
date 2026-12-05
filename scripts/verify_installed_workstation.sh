#!/usr/bin/env bash
# Build the tracked source and verify the installed toolkit on invented data.
set -euo pipefail

if [[ $# -ne 1 ]]; then
  printf 'Usage: bash scripts/verify_installed_workstation.sh NEW_OUTPUT_DIRECTORY\n' >&2
  exit 2
fi

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
parent="$(cd "$(dirname "$1")" && pwd -P)"
out="$parent/$(basename "$1")"
# Compare identities, not spelling: pwd -P can retain a case alias.
ancestor="$out"
while :; do
  if [[ "$ancestor" -ef "$repo" ]]; then
    printf 'Choose a new output directory outside the Git checkout.\n' >&2
    exit 2
  fi
  [[ "$ancestor" != / ]] || break
  ancestor="${ancestor%/*}"
  ancestor="${ancestor:-/}"
done
mkdir "$out"
mkdir "$out/source" "$out/wheels"

git -C "$repo" rev-parse HEAD > "$out/SOURCE_COMMIT.txt"
git -C "$repo" archive "$(cat "$out/SOURCE_COMMIT.txt")" pyproject.toml README.md src |
  tar -xf - -C "$out/source"

toolkit_python="${TMEM_PYTHON:-python3}"
unset PYTHONPATH PYTHONHOME
export MPLBACKEND=Agg
"$toolkit_python" -m venv "$out/venv"
installed_python="$out/venv/bin/python"
installed_cli="$out/venv/bin/tmem-align"
"$installed_python" -m pip wheel --no-deps --wheel-dir "$out/wheels" "$out/source"
wheels=("$out"/wheels/tmem_neuron_aligner-*.whl)
if [[ ${#wheels[@]} -ne 1 || ! -f ${wheels[0]} ]]; then
  printf 'Expected exactly one TMEM106B wheel.\n' >&2
  exit 1
fi
"$installed_python" -m pip install "${wheels[0]}[nd2]"

cd "$out"
"$installed_cli" trace-original-nd2-well --help
"$installed_cli" demo --out "$out/demo"
"$installed_cli" verify "$out/demo"
"$installed_cli" demo --out "$out/demo" --resume

"$installed_python" -I - <<'PY'
import json
import platform
import sys
from importlib.metadata import version
from pathlib import Path

import nd2
import tmem_align

prefix = Path(sys.prefix).resolve()
for module in (tmem_align, nd2):
    if not Path(module.__file__).resolve().is_relative_to(prefix):
        raise SystemExit(f"{module.__name__} did not load from the isolated environment")

demo = json.loads(Path("demo/DEMO_RESULT.json").read_text(encoding="utf-8"))
shift = demo["observed_shift_yx_px"]
sums = demo["known_truth"]["nuclear_signed_sums"]
if shift != [-4, 6] or sums != [500, -50]:
    raise SystemExit("Generated alignment or signed nuclear sums differ from known truth")

receipt = {
    "status": "passed",
    "scope": "installed wheel and generated known-truth data",
    "source_commit": Path("SOURCE_COMMIT.txt").read_text(encoding="utf-8").strip(),
    "platform": platform.platform(),
    "python": platform.python_version(),
    "toolkit": version("tmem-neuron-aligner"),
    "nd2": version("nd2"),
    "observed_shift_yx_px": shift,
    "generated_nuclear_signed_sums": sums,
}
Path("WORKSTATION_SMOKE.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
PY

printf 'Read the synthetic smoke receipt at %s\n' "$out/WORKSTATION_SMOKE.json"
