#!/bin/bash
#SBATCH --job-name=tmem-synthetic-tracking
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=2
#SBATCH --mem=4G
#SBATCH --time=00:30:00
#SBATCH --gres=lscratch:5
#SBATCH --output=slurm-%j.out
#SBATCH --error=slurm-%j.err

set -euo pipefail
umask 077
[[ "$#" -eq 0 ]] || { printf 'No positional inputs are accepted.\n' >&2; exit 2; }
[[ "${SLURM_JOB_ID:-}" =~ ^[0-9]+$ ]] || { printf 'Submit this job with sbatch.\n' >&2; exit 2; }
: "${TMEM_REPO:?set exact checkout directory}" "${TMEM_PYTHON:?set venv Python}"
: "${TMEM_OUTPUT:?set durable output directory}" "${TMEM_EXPECTED_COMMIT:?set full commit SHA}"
: "${TMEM_PROFILE:?set explicit synthetic profile}" "${TMEM_PROFILE_SHA256:?set exact profile SHA-256}"
[[ "$TMEM_REPO" = /* && "$TMEM_PYTHON" = /* && "$TMEM_OUTPUT" = /* && "$TMEM_PROFILE" = /* ]] || exit 2
[[ -x "$TMEM_PYTHON" && -d "/lscratch/$SLURM_JOB_ID" ]] || { printf 'Python or allocated lscratch unavailable.\n' >&2; exit 2; }
export TMPDIR="/lscratch/$SLURM_JOB_ID" PYTHONDONTWRITEBYTECODE=1
export OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 MPLBACKEND=Agg
cd "$TMEM_REPO"
exec "$TMEM_PYTHON" -I -B scripts/run_biowulf_synthetic.py benchmark \
  --expected-commit "$TMEM_EXPECTED_COMMIT" --scratch "$TMPDIR" --out "$TMEM_OUTPUT" \
  --profile "$TMEM_PROFILE" --expected-profile-sha256 "$TMEM_PROFILE_SHA256"
