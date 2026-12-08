# Continue on another workstation

Bring over the exact source revision and this repository's [agent instructions](../../AGENTS.md).
Open that checkout as a project in Codex. Use the existing project state and
evidence files for the durable record, and check their dates before relying on
an execution status. Keep any host-specific settings in the appropriate local or
managed profile. A reviewed source-only `.codex` project setup can travel with
the source once the original machine's setup is captured. Credentials, personal
configuration, transcripts, and unpublished study artifacts belong in their
approved systems. A new workstation needs its own supported Python environment
and access to any authorized data. Install permissions on one device do not
transfer to another.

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
