# Continue on another workstation

Start from the public GitHub repository and use the reviewed branch and exact
commit in the release record. Use a fresh checkout; do not replace another
workstation's active checkout or experiment files.

```bash
git clone --single-branch --branch "$TMEM_BRANCH" https://github.com/siamakenna/tmem-neuron-aligner.git tmem-align
cd tmem-align
git merge-base --is-ancestor "$TMEM_COMMIT" "origin/$TMEM_BRANCH"
git switch --detach "$TMEM_COMMIT"
test "$(git rev-parse HEAD)" = "$TMEM_COMMIT"
```

On an offline workstation, use a verified source-only snapshot or incremental
bundle as a fallback. Verify its transfer digest and exact source binding.
Do not copy a mixed research checkout or use recurring ZIP transfers in place
of the public source branch.

Open the pinned checkout as a project in Codex. Read the project
[agent instructions](../../AGENTS.md) and [development commands](../../CLAUDE.md).
Credentials, personal settings, authentication sockets, transcripts and
unpublished study artifacts belong in their approved systems. Use a fresh
Python environment; a receiving device needs its own approved data access.
See [source-only releases](SOURCE_ONLY_RELEASE.md) for the publication boundary.

Check the dates in the project state and evidence files before relying on a
recorded execution status. Keep host-specific settings in the appropriate local
or managed profile. A reviewed source-only `.codex` project setup can travel
with the source once the original setup is captured. Confirm installation
permissions on the receiving workstation.

## Verify the pinned source before moving study work

From the checked-out repository, use approved Python 3.10 or newer and an
approved dependency source. Point `TMEM_PYTHON` to the intended interpreter if
it differs from `python3`. The command builds the tracked source at `HEAD`,
creates a fresh environment, and invokes the installed commands outside the
checkout. Select a new output directory with an existing parent.

```bash
git rev-parse HEAD
bash scripts/verify_installed_workstation.sh "$(dirname "$PWD")/tmem-workstation-$(date +%Y%m%d-%H%M%S)"
```

If installation requires an approved offline wheelhouse, use your organization's
pip configuration. Keep package versions and dependencies with the receipt if
you need to reproduce the identical environment later.

Open `WORKSTATION_SMOKE.json` in the output folder. It records the source commit,
platform, Python and package versions, and the generated numerical checks. Open
`demo/START_HERE.html` to inspect the verified generated example. The expected YX
shift is `[-4, 6]` pixels and the two signed nuclear sums are `[500, -50]`.
`Installed workstation smoke` runs the same command on macOS and Linux in
GitHub Actions and uploads the generated software receipt per operating system.

## Measure whether another operator can use it

1. Give a second operator the pinned source and these instructions. Record time
   to first verified result, whether they needed assistance, and any failed step.
2. Compare the generated numeric checks and output verification on both devices.
   Record platform-specific installation failures and provide one actionable next
   check in the run notes.
3. Evaluate authentic data in the approved study environment as a separate test.
   Freeze a held-out sample and a common comparison population. Keep all eligible,
   matched, excluded, and unevaluable denominators. Use independent annotations
   when evaluating detection or identity accuracy.
4. Before wider distribution, settle the license, intended audience, supported
   environments, and usable sample inputs. For larger runs, measure runtime,
   peak memory, storage, and resume behavior on an authorized representative
   workload. Keep unpublished inputs and results out of public software receipts.

The workstation check covers the installed commands and generated fixture.
Authentic ND2 execution, count agreement, and scientific validation have their
own evidence and acceptance checks.

For commands that require `--source-root`, the original frozen checkout remains
valid. The integrated checkout also carries two digest-checked historical
reference files under `docs/reference_source/36cc9830/`. They are inert inputs
for historical snapshots and writer-receipt checks. The active registration
code remains at its usual package paths. The reader verifies the supported
checkout layout, including the moved alignment implementation, before using
an archived reference. A receipt claiming a different writer still fails.
