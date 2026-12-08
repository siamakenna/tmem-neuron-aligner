# Source-only releases

Publish reusable software, documentation, templates and explicitly invented
test fixtures. Clearly label generated measurements and receipts as software
verification; they do not establish experimental accuracy or scientific results.

Keep original microscopy, confidential count reports, producer evidence,
independent review annotations, actual counts and neuronal death, puncta or
other phenotype findings outside Git. This includes derived images, figures,
notebooks, presentations and execution receipts that expose those results.
Permission to release personal software does not authorize use or publication
of collaborator data.

Choose a separate approved analysis root, for example:

```text
TMEM_PRIVATE_ROOT/
  inputs/
  count-reports/
  producer-evidence/
  reviewed-evidence/
  measurements/
  figures/
  presentations/
  private-runs/
```

Use new external paths for public generated demonstrations too. Store generated
software verification receipts separately from private experimental receipts.

## Pre-commit and pull request checklist

1. Start from the reviewed public GitHub base on a new feature branch. Do not
   merge or cherry-pick mixed private research history.
2. Explicitly stage the reviewed files. Check each changed blob, including
   structured examples, embedded HTML data and templates. Check that fixtures
   are invented and contain no real identifiers, annotations or findings.
3. Compare the staged files against an independently reviewed UTF-8 allowlist
   stored outside the checkout. Each line is a lowercase SHA-256 digest,
   two spaces and the exact repository-relative path.

   ```bash
   git diff --cached --check
   git diff --cached --name-status
   python3 scripts/verify_source_only_release.py --allowlist "$TMEM_REVIEWED_ALLOWLIST"
   ```

   The guard requires the exact nonempty set of staged source additions and
   modifications. It checks staged bytes, not unstaged edits, requires
   regular UTF-8 files of at most 256 KiB and refuses unsupported paths,
   obvious credential formats and recognizable machine locators. Exit 0
   means the mechanical check passed; a nonzero exit means stop and
   investigate. It cannot establish that rows, embedded content or earlier
   commits are safe; manual review is still required.
4. Run the applicable tests and installed smoke from a fresh external working
   directory. Before pushing, inspect every introduced commit and blob.
   Verify the remote SHA and CI against it. Do not upload output folders,
   mixed bundles, credentials or unpublished results with the PR.
