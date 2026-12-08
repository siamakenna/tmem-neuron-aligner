# Biowulf: source-only tracking validation

These jobs generate invented 488 metadata. They never look for microscopy files,
run the production tracker, or invoke the authentic adapter. Submit via
`sbatch`; do not run analysis on the login node. See NIH's [Biowulf User
Guide](https://hpc.nih.gov/docs/b2-userguide.html) for Slurm and allocated
`/lscratch/$SLURM_JOB_ID`.

Use a checkout of the exact handoff commit and an approved Linux x86-64 Python
3.12.5 installation. Check the site's available Python modules or use an
approved user-managed interpreter. The commands use a new Linux venv on
approved shared storage; never copy the Mac venv. Set these shell variables to
your own approved directories:

```bash
export TMEM_REPO=/absolute/path/to/verified/checkout
export TMEM_ENV=/absolute/path/to/new/venv
export TMEM_RUN_ROOT=/absolute/path/to/approved/shared/run-area
export TMEM_EXPECTED_COMMIT='<full SHA from the release handoff>'
cd "$TMEM_REPO"
test "$(git rev-parse HEAD)" = "$TMEM_EXPECTED_COMMIT"
test -z "$(git status --porcelain --untracked-files=all)"
python3.12 -c 'import sys; assert sys.version_info[:3] == (3, 12, 5)'
python3.12 -m venv "$TMEM_ENV"
export TMEM_PYTHON="$TMEM_ENV/bin/python"
"$TMEM_PYTHON" -m pip install --only-binary=:all: -r requirements-biowulf-py312.txt
"$TMEM_PYTHON" -m pip install --no-build-isolation --no-deps -e "$TMEM_REPO"
"$TMEM_PYTHON" -m pip check
"$TMEM_ENV/bin/tmem-align" --help
umask 077
mkdir -p "$TMEM_RUN_ROOT/logs"
```

Use the approved pip index or stage trusted public wheels on an authorized
networked workstation. For an offline install, substitute
`--no-index --find-links "$TMEM_WHEELHOUSE"` on the requirements installation.
No ND2, viewer, GPU, or model extras are needed for these jobs.

```bash
unset TMEM_PROFILE TMEM_PROFILE_SHA256
export TMEM_OUTPUT="$TMEM_RUN_ROOT/smoke"
sbatch --output="$TMEM_RUN_ROOT/logs/smoke-%j.out" \
  --error="$TMEM_RUN_ROOT/logs/smoke-%j.err" scripts/biowulf_smoke.sbatch

export TMEM_PROFILE="$TMEM_REPO/configs/biowulf_tracking_synthetic.example.json"
export TMEM_PROFILE_SHA256="$(sha256sum "$TMEM_PROFILE" | cut -d ' ' -f 1)"
export TMEM_OUTPUT="$TMEM_RUN_ROOT/phase6-heldout"
sbatch --output="$TMEM_RUN_ROOT/logs/tracking-%j.out" \
  --error="$TMEM_RUN_ROOT/logs/tracking-%j.err" scripts/biowulf_tracking_benchmark.sbatch
```

Both jobs request 2 CPUs, 4 GB RAM and 5 GB job-local scratch. The benchmark
requires an exact synthetic profile with `experimental_affine: true`; the
smoke job accepts no profile and runs the Phase 5 comparisons. Affine rescue
and uncertainty are experimental diagnostics, not production defaults.
Phase 6's separate authentic-format CLI retains all custody gates and defaults
to **no affine rescue** unless `--experimental-affine` is given. Neither Slurm
job allows that CLI path.

Success prints `VERIFIED_COMPLETE` and writes `completion.json` last. It records
the exact Git SHA, profile digest, runtime and artifact hashes.
The same clean checkout/profile/output resubmission returns `VERIFIED_REUSE`
only after all hashes match. If interrupted before the marker or any file is
missing/changed, keep the directory for diagnosis and use a new
`TMEM_OUTPUT`; never merge partial runs. A completion marker is a local
integrity check, not a signature or institutional authorization. Check the
logs and `sacct -j JOB_ID --format=JobID,State,ExitCode,Elapsed,MaxRSS`.

For an optional independent recount with a local Node.js installation, run:

```bash
node scripts/verify_phase6_results.mjs \
  "$TMEM_OUTPUT/heldout/results=$TMEM_OUTPUT/heldout/inputs/truth.json"
```

The verifier has no npm dependencies and uses synthetic truth only.
