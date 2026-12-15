# Durable work queue

This source-only implementation keeps a finite task list, immutable input and
source bindings, attempt receipts, logs and verified output hashes. It is opt-in:
it does not replace existing scientific entrypoints, resubmit completed jobs,
change scientific gates or start a background service.

## What is connected

| Component | Implemented behavior | Activation boundary |
|---|---|---|
| `queue.py` | Validates an explicit manifest; checks dependencies, fixed inputs, executables, deadlines, attempt caps, acceptance commands and output hashes; resumes successful tasks without executing them again | `run` is dry-run unless `--execute` is supplied |
| `demo.py` | Exercises real imported archive and nuclear-measurement functions with tiny generated arrays; verifies exact values and unchanged output on resume | Generated fixture only; no microscope files, models or segmentation |
| `backlog.json` | Separates ready software fixtures from unavailable source, records, reference decisions and deployment approval | Each entry states its acceptance test; descriptive backlog entries are not executable commands |
| `evidence.py` | Admits source-bound record/reference metadata using an operator-pinned authority registry; deduplicates events and identifies only affected task IDs | Evidence eligibility never creates execution permission; production templates initially admit nobody |
| `continuation.py` | Connects authenticated evidence to only the affected tasks in an exact reviewed execution manifest; records outcomes and reuses completed outputs | Dry-run by default; explicit config-SHA review and `--execute` required; blocked declarations remain blocked |
| `cloud_pr.py` | Issues finite source-only proposal work orders; limits attempts, active work and patch scope; stops after repeated failure | Provider is `NOT_CONFIGURED`; no LLM/API service, paid account, repository setting or unattended code executor is activated |
| `nih_batch.py` | Prepares immutable bounded batch controls, explicit submission intent, component workers and failure-aware collection | Requires exact operator-reviewed plan, a staged NIH runtime and allocated verification; no NIH deployment has been performed by this source change |
| `fs_lock_probe.py` | GENERATED two-descriptor, two-process and queue-level lock probe for a proposed run-root filesystem; writes one new receipt | Run only inside an approved allocation on the actual storage; local results do not describe NIH storage |

The queue is an execution guard, not an OS sandbox. Reviewed commands retain the
operator's file/network permissions. Incoming records cannot provide commands.
All code/configuration used by a command must be declared as pinned inputs.
Runtime executables are fingerprinted; a complete scientific dependency/model
contract must be supplied as a verified prerequisite receipt. No module installs
packages, loads checkpoints, changes a production runtime or contacts NIH on
import.

## Run the generated integration fixture

Use a supported Python with NumPy. From the repository root:

```bash
python -m unittest discover -s tests/durable_queue -v
python -m tools.durable_queue.demo prepare .tmem-work/example-001
python -m tools.durable_queue.queue validate .tmem-work/example-001/MANIFEST.json
python -m tools.durable_queue.queue run .tmem-work/example-001/MANIFEST.json .tmem-work/example-001/queue generated-measurement
python -m tools.durable_queue.queue run .tmem-work/example-001/MANIFEST.json .tmem-work/example-001/queue generated-measurement --execute
python -m tools.durable_queue.queue run .tmem-work/example-001/MANIFEST.json .tmem-work/example-001/queue generated-measurement --execute
```

The first `run` describes eligibility without running a command. The next writes
two tiny generated outputs and acceptance receipts. The final call must report
`reused: true`, with output bytes and modification times unchanged. Select a new
workspace after modifying the source/manifest; do not edit a bound run to make
an old success appear current. Generated run products stay outside Git.

For the complete imported fork tests, use the separate scoped CI job or a
compatible software-test environment:

```bash
PYTHONPATH=src python -m pytest --import-mode=importlib -q tests/longitudinal_counts
```

The fork's original four analysis modules remain unchanged. Its explicit
13-acquisition population-count profile is separate from the NIH 14-visit
workflow; it does not establish individual identity, death or applicable
experimental assignments. See [source integration](../../docs/source_integration/FORK_INTEGRATION.md).

## Task manifests and recovery

A queue manifest has `schema_version: 1`, an ID, source root/revision, total
runtime budget, maximum task count, path/SHA-256 inputs and a finite task DAG.
Every ready task specifies an absolute executable plus argv, working directory,
outputs, deadline and acceptance commands. There is no shell interpolation.
Commands receive a small explicit environment rather than inherited secrets.
Pass required settings as pinned configuration/argv.

Initial states are `READY`, `BLOCKED_SOURCE`, `BLOCKED_RECORDS`,
`BLOCKED_REFERENCE` and `NEEDS_APPROVAL`. Dependencies must succeed with intact
receipts and outputs. Software/fixture tasks allow at most two explicitly
requested attempts; failed acceptance checks, invalid bindings, scientific work
and interrupted/stale claims cannot silently enter an automatic retry loop.
Logs are bounded and persisted. Concurrent claims are excluded. A stale claim
is stopped conservatively, not interpreted as an unstarted task.

### Claim ownership (R1)

A process that owns a run's claim uses exactly one lock descriptor for it.
`run()` never reopens or re-probes `.queue.lock` while it holds the claim, and a
nested claim request in the same process is refused. External `status` still
probes once, read-only. Locally this changes no observable behaviour; it removes
a dependence on per-descriptor `flock` semantics, which some network
filesystems emulate with per-process record locks. Local tests do not establish
NIH storage semantics: run `python -m tools.durable_queue.fs_lock_probe
--target <run-root parent> --out <new receipt>` inside an approved allocation on
the actual storage and stop the pilot unless it reports
`SUITABLE_FOR_FLOCK_RUN_ROOTS`.

### Output ownership and freshness (R2)

Before an attempt, the queue leases every declared output, all-or-nothing, in
canonical-path order. A lease is a complete file published with `link(2)` in a
`.tmem-output-leases/` directory beside the real output path, so every run whose
declarations resolve to the same file (different run directories, aliased or
nested source roots) meets the same owner. Leases are never removed
automatically; a conflicting, unreadable or foreign lease blocks before
execution and is preserved. Use new output paths in a new reviewed manifest
rather than releasing another run's outputs.

- A first attempt is refused (`PREEXISTING_OUTPUT`, no attempt consumed) if any
  output already exists. An old file is never accepted merely because it is
  present after a successful command.
- A success records the attempt nonce (also exported to commands as
  `TMEM_QUEUE_ATTEMPT_NONCE`), each output's sha256/size/device/inode, and the
  leases. Absent-before plus present-after under an exclusive lease binds the
  file to the attempt window; this is not an OS sandbox.
- Every attempt records `post_attempt_outputs`. Before a permitted retry, only
  files identical to that record (sha256, size, device, inode) are preserved
  with `link`+`unlink` into `.tmem-output-leases/partial/`; never copied,
  overwritten or deleted. A changed file blocks the retry.
- Hash-verified successful resume is unchanged and does not rerun commands.

Scientific execution additionally requires a canonical admission whose SHA is
already pinned in the reviewed task's `authorization_sha256`. It names queue,
task-definition hash, input-binding hash, approver, approval reference and
evidence. `approved: true` by itself cannot authorize execution. The task hash
omits only `authorization_sha256`, avoiding circular approval hashes. Use the
helpers in `queue.py`; do not hand-implement its canonical serialization.
Blocked scientific tasks need a new reviewed manifest/output root after their
prerequisites are resolved. Historical attempts and native-run authorizations
are not reset or reused.

## Records and annotations: event-driven, not repeated searching

1. Keep the existing review panels and authoritative-record request. Have the
   experiment owner approve who may supply each specific record/reference scope.
2. Copy `templates/reviewer_registry.json` and `templates/evidence_policy.json`
   into a private control directory. The empty public registry deliberately
   permits no reference decisions. Add approved identities/roles/scope and an
   authority reference, then independently pin its exact file hash in the policy.
   Configure an institution-approved authenticated ingress, with a private random
   key outside the inbox/ledger and its hash pinned in the policy. The public
   template is deliberately `NOT_CONFIGURED`. The trusted ingress signs an event
   only after verifying the actual submitter and artifact; merely typing an
   approved reviewer's name cannot authenticate a review. Do not put keys in Git,
   this handoff, an annotation form or an external model prompt.
3. Freeze case/source hashes, the full annotation-ID roster, allowed decisions,
   exposure states and the number of independent reviewers. Declare only the
   task IDs affected by each evidence scope. Do not replace these with a filename
   match or a self-reported qualification.
4. Put final metadata artifacts in the approved inbox. A small event names its
   ID, kind, reviewer/custodian, scope, source hash and artifact path/hash. Event
   objects cannot carry a command, execution approval or a new scientific policy.
5. Validate, then record that exact event:

```bash
python -m tools.durable_queue.evidence --policy PRIVATE_POLICY.json --event PRIVATE_EVENT.json --inbox PRIVATE_INBOX --ledger PRIVATE_LEDGER --ingress-key PRIVATE_KEY
python -m tools.durable_queue.evidence --policy PRIVATE_POLICY.json --event PRIVATE_EVENT.json --inbox PRIVATE_INBOX --ledger PRIVATE_LEDGER --ingress-key PRIVATE_KEY --record
```

Events and durable evidence receipts carry domain-separated HMAC authentication.
The consumer rechecks receipt signatures and identities before counting reviewer
quorum. This authenticates the configured ingress, not the scientific truth of a
label; an approved ingress and key-management arrangement remain required.

The result lists affected eligible task IDs or `MISSING_REQUIRED_REVIEW` /
`NEEDS_ADJUDICATION`. Identical event/evidence ingestion is idempotent. A changed
recorded event is rejected. The consumer reads metadata, not native images; it
cannot establish reviewer credentials, image truth or correct experimental
records independently of the approved registry and binding contract.

`INDETERMINATE` and `NONE` can be complete reference decisions when the policy
permits them. A blank form is not a reference. AI image opinions, synthetic
fixtures and agreement between agents remain separate from independent
qualified reference decisions. Technical absence, dim red signal and count loss
must not be silently converted into death, survival or censoring.

An admitted event proposes only affected continuations. Existing unchanged
measurements and valid outputs remain reused. A scientific task still needs its
separate reviewed execution manifest/admission; arrival of a record cannot grant
permission to change a matching threshold, gate, segmentation model or endpoint.

## Run only the affected continuation

The metadata intake and the queue are connected by `continuation.py`. Its config
pins the exact backlog, evidence policy and executable queue manifest, their
source revision, allowed task IDs and any already approved task admissions.
Private inbox/evidence/run directories are explicit. The event supplies no
commands. A task is selected only when its declared trigger includes the arriving
evidence scope, all of that trigger's required evidence is eligible, and the task
ID is in the reviewed continuation allowlist.

```bash
python -m tools.durable_queue.continuation PRIVATE_CONTINUATION.json PRIVATE_EVENT.json --ingress-key PRIVATE_KEY
python -m tools.durable_queue.continuation PRIVATE_CONTINUATION.json PRIVATE_EVENT.json --ingress-key PRIVATE_KEY --config-sha256 OPERATOR_REVIEWED_CONFIG_SHA256 --execute
```

Dry-run validates declarations and authenticity without recording an event or
running a command. An executed continuation records authenticated evidence,
checks quorum, calls the existing queue once per selected task and persists an
outcome summary. Successful tasks reuse verified outputs; a previous failed or
stopped attempt is retained without an automatic retry. Unrelated tasks do not
execute. Changing the source, policy, manifest or configuration requires a new
reviewed continuation rather than modifying a bound run.

The descriptive backlog is not a command source. A `BLOCKED_RECORDS` or
`BLOCKED_REFERENCE` declaration is never flipped by this driver. If the affected
work lacks a separately reviewed executable manifest/admission, the result is
`NEEDS_REVIEWED_MANIFEST`. Arriving annotations cannot authorize a new scientific
experiment, threshold change or production rerun.

This is a finite command intended to be called by an institution-approved
artifact-arrival handler or reviewed batch stage. It does not install a watcher,
start a persistent LLM, poll an inbox indefinitely or create an external service.
The generated integration test exercises signed metadata through actual command
execution and verified replay; it is not a real-data or clinical evaluation.

## Cloud PR work

The supplied policy permits at most one active work item, two attempts per task,
30 minutes per attempt, two open PRs and zero new paid-service spending. It
allows only a small explicit source/test/doc subset. Scientific code, workflows,
the queue's own controls, policy/backlog, data, credentials and archives are
protected. Orders are tied to exact source/backlog/policy hashes and draft PRs;
merge/force push and scope expansion are rejected.

This is a prepared handoff and audit boundary, not a claim that an external
provider's billing/runtime is enforced. An approved provider/credential and its
own hard runtime/spend controls must be configured outside this source change
before unattended code work can be enabled. The default does not start that
service. Do not equate a token budget with a dollar limit or assume a ChatGPT
subscription supplies API credit.

## NIH handoff

Start with the generated fixture, not a cohort rerun. On an approved staged
checkout, use `python -m tools.durable_queue.nih_batch --help`. Prepare a plan
with an explicit site-reviewed partition, CPU, memory, walltime, worker count
(maximum four), total task and CPU budget. Pin prerequisite receipts and the
scientific runtime/model contract. A clean tracked source revision must match.
Review the exact generated plan SHA before an explicit submission.

Each array element owns a dependency component and its durable queue state.
Workers validate prerequisites and receipts rather than relying on Slurm exit
code alone. An `afterany` collector accounts for success, failure, blocked and
missing task outcomes. Submission intent is recorded before scheduler calls; an
uncertain submission must be reconciled against actual accounting, never blindly
retried. A changed plan, source, prerequisite or input fails closed.

### Failure-aware collection (R3)

The collector fixes its reporting directory from the plan path supplied by the
reviewed `collect.sbatch` before parsing the plan; no plan field can redirect it.
If the plan, review/admission, source/runtime/prerequisite bindings or a prior
collection cannot be trusted, it writes an exclusive
`COLLECTION_FAILURE-<job>.json` with status `UNTRUSTED`, the failed stage and
reason, `permission_to_proceed: false`, and the existing receipts it preserved.
A task roster and denominator are reported only when the plan bytes equal the
admitted plan; otherwise both are `UNAVAILABLE`. Invalid worker evidence marks
its tasks `FAILED`. Queue state is opened read-only; the collector never creates
it. Nothing here yields `PASS` or retries science.

### Reconciliation of uncertain submissions (R3)

Submissions now carry `--job-name=tmemq-<plan12>-worker|collect` and
`--comment=tmem:<plan_sha256>`, and each intent records user, working directory,
script, job name, comment, plan and review SHA.

1. Wait at least five minutes, then run `nih_batch reconcile PLAN.json` once. It
   makes one live (`squeue`) and one historical (`sacct`) query, never submits,
   and writes `RECONCILIATION-<n>.json`. At most two querying rounds per batch
   root; then escalate to the scheduler operator.
2. A match needs job name **and** user, working directory, submit-time window
   and, where present, the plan comment; a matching name alone is not enough.
   Zero or multiple matches, unavailable accounting or conflicting evidence
   (including a job ID that differs from a recorded result) are explicit
   `UNRESOLVED_*` outcomes.
3. Only `ARRAY_ESTABLISHED_COLLECTOR_ABSENT` (exactly one array, no matching or
   unresolved collector) permits `nih_batch submit-collector PLAN.json --review
   R --review-sha256 S --execute`, once, under a durable
   `COLLECTOR_RECOVERY_INTENT.json`, with the original review still valid.
4. The array is never resubmitted from a batch root. A batch that cannot be
   reconciled needs a new reviewed batch root.

After real NIH acceptance, all inputs, runtime, code, outputs and logs must be on
durable cluster storage; no Mac callback, fresh login or external-agent command
receiver may be required by a running job. This repository change does not
certify that deployment. It makes no SSH/MFA workaround, cron service or
unrestricted cluster agent. Historical source/run gates remain in force.

## Current boundaries

- Public main and the useful public fork are consolidated in an isolated branch.
  The later private execution commit/recovery bundle is unavailable here and
  remains a source-restoration backlog item. It has not been reconstructed from
  reports or overwritten.
- CI and local generated checks concern software behavior. They are distinct
  from scientific validation and actual Slurm deployment.
- Existing cohort processing, masks, red measurements, clips, failed attempts,
  original recovery bundle and frozen scientific versions are preserved.
- Independent reference decisions and authoritative experimental/acquisition
  records remain external inputs. The queue can stop asking for them repeatedly
  and react to valid arrivals; it cannot manufacture them.
- R1–R3 do not address: evidence-ledger deletion/rollback, independent issuer or
  approver authentication, actual Git-tree validation for cloud proposals,
  production evidence intake or real NIH deployment. The cloud provider remains
  `NOT_CONFIGURED`.
