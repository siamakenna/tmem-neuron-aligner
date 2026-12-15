# Private 488 cohort admission

This metadata-only command checks prerequisites for adjacent comparisons; it does not read images,
run a comparator or tracker, issue authorization, verify a signer's authority, or claim physical
provenance from the declarations. The longitudinal diagnostic runner remains synthetic-only.

```sh
python scripts/run_cohort_admission.py \
  --bundle /private/work/sparse-receipt.json --expected-bundle-sha256 <trusted-bundle-hash> \
  --evidence /private/work/admission-evidence.json --expected-evidence-sha256 <trusted-evidence-hash> \
  --out /private/work/new-admission-output
```

Supply both expected exact file SHA-256s from independently obtained, approved custody. Do not
calculate a fresh expected hash from an untrusted packet and call it verification. The first input
is the existing [sparse input v1](SPARSE_TRACKING_BENCHMARK.md); the companion evidence binds to
its normalized population, covers exactly one experiment/plate, and never changes the v1 receipt.
The software validates declarations and the hashes supplied by the operator, not the physical
specimen or the trustworthiness of a signer. The authorization check must cover exact local
488 **metadata analysis** over that population and visit; no arbitrary or later image access is granted.

Companion keys: `schema_version` = `tmem.cohort_admission_evidence.v1`, `evidence_type` matching the
bundle, `experiment_id`, `plate_id`, `population_sha256` from the existing sparse population digest,
and `visits`. Each visit contains exactly `well`, `site_or_scope`, `day`, `acquisition_id` (null
if unverified), and `checks`. Allowed check names:

- `acquisition_and_selectors`, `physical_fov`, `registered_lineage`
- `registration_and_image_quality`, `detection_roster`, `exact_local_488_authorization`

Each provided check has `status` (`VERIFIED`, `INCOMPLETE`, `BLOCKED`, or `NOT_EVALUATED`) and
`receipt_ref` (an opaque evidence identifier required for VERIFIED). Omitted checks are incomplete.
The command never follows a locator or receipt reference. For authentic rows the scope must be
`physical-site`, and both original and registered sources must have known container IDs and
canonical indexed selectors, e.g. `series=0;scene=NA;position=0;t=0;z=0;c=2`. This example is syntax,
not a mapping for any image. Use zero-based indices without leading zeros; only proven inapplicable
axes may use `NA`, and channel always needs a numeric index. Sparse v1 verifies structural channel
`488` separately. Unrepresentable projections remain incomplete. The same acquisition, original
hash and selector cannot count across visits or scopes even under different container IDs.

Both adjacent scheduled visits must pass registration and evidence gates. Eligible source
detections must have matching frozen production outcomes for that exact population, with declared
implementation/config hashes checked against the frozen source snapshot and an explicit provenance
ID. A missing baseline row or failed target does not mean no match. A verified observed-empty
destination is distinct from a nonempty destination where all detections fail. Fixture-only
controls exercise these checks without contributing authentic counts.

The private output `MULTIWELL_COHORT_MANIFEST.json` contains all nine visit slots and eight
adjacent pairs per scope, with reason codes and method results `NOT_EVALUATED`. A single qualifying
well is not multiwell-ready, but qualified pairs are retained. The target of 8–12 is a scientific
sampling decision, not a forced eligibility cutoff. The semantic cohort hash binds the normalized
population, evidence, baseline and admitted pairs separately from the two exact input-byte locks.
Reuse only independently verified outputs; changed or interrupted jobs need a new directory.
The output does not create accepted links, labels, or biological measurements.
