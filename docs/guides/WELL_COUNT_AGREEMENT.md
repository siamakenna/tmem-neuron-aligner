# Count comparison scope and publication plan

A count attached to a well and a measurement slot has well-level scope. Use a field-level pair only when the acquisition and producer records identify the same source image, visit or plane, physical scoring region, object definition, and edge rule. The available workbook lineage supports a well-level count stream. The field crosswalk and a same-footprint well-level pipeline total remain open evidence requirements. Keep the raw count stream distinct from formula-derived display values.

## Comparison routes

| Route | Evidence required | Result supported |
| --- | --- | --- |
| Field-level | One exact source plane and scoring region shared by both methods. Keep the full image context through detection and apply the reviewed inclusion rule when counting. | A first admitted pair gives one descriptive count difference and a technical replay check. |
| Well-level | An explicit experiment and plate crosswalk, a measurement-slot mapping to the recorded acquisition or visit, and the complete measured field set or exact assembled region shared by both methods. | A comparable count per reviewed well and slot, with measured and unresolved coverage reported. |

For a well-level sum, each field's counting region must contribute once. Review physical overlap, coordinate transforms, missing sites, and border rules before admitting the sum. If fields overlap, define a common assembled footprint and a reviewed deduplication or inclusion rule upstream. The comparison can then use one count from that assembled region. The existing dataset workflow describes authenticated site geometry and well assembly. [Full-dataset workflow](../../tools/full_dataset_v2/README.md)

## Run the well-level check

Run on the approved workstation or allocated compute environment that holds the reviewed inputs. Keep real input tables, review evidence and output tables in approved storage. Supply the manifest digest from the reviewed handoff and select a fresh output directory.

```bash
python3 tools/full_dataset_v2/well_count_agreement.py \
  --manifest "$TMEM_REVIEWED_MANIFEST" \
  --manifest-sha256 "$TMEM_REVIEWED_MANIFEST_SHA256" \
  --output "$TMEM_NEW_RESULTS"
```

The JSON manifest uses schema `tmem.well_count_agreement.v1`. Under `inputs`, give `reported` and `pipeline` entries with `path` relative to the manifest directory and `sha256` for the exact CSV bytes. In `wells`, supply one reviewed entry per comparison key:

- `well`, `slot`, `experimental_unit` and `scope_review_ref`.
- `object_rule`, `edge_rule` and `reported_footprint_sha256`.
- `aggregation_rule` set to `sum_nonoverlapping_fields` or `one_assembled_region`, with the reviewed field roster under `fields`. Each member supplies `field_id` and `footprint_sha256`. An assembled-region entry uses one constituent whose footprint matches the reported region.

The reported CSV uses `well`, `slot`, `status`, `count`, `footprint_sha256`, `object_rule` and `edge_rule`. The pipeline CSV adds `field_id` so every expected contribution can be checked. Observed statuses use `observed` for a positive integer or `observed_empty` for a measured zero. Use `missing`, `failed` or `excluded` with a blank count for unresolved observations.

Use the same literal well and slot keys in both tables. Qualify well keys by acquisition or plate if names repeat across sources in one packet. Bind the source and physical region in the footprint records. Use the experimental units from the reviewed design.

The tool checks byte-level input identity and consistency with the supplied scope review. Acquisition records and the reviewed coverage plan establish that the regions physically match and that a field sum is disjoint. Extra, missing or repeated contributions, incompatible rules and unreviewed keys are excluded with reasons.

- `pair_ledger.csv` records each disposition and supplies the matched paired mean and signed difference for a difference-versus-mean plot. The signed difference is pipeline minus reported. `observed_pipeline_fields` counts observed expected field IDs. A separate footprint or rule mismatch can still exclude the pair.
- `experimental_unit_ledger.csv` records per-unit coverage and mean differences. Units with no matched slots retain blank means.
- `summary.json` records both table hashes and the descriptive differences. With unequal paired observations per unit, compare the pair-weighted means with the means that give each matched experimental unit equal weight. These summaries express different weightings of the observed pairs and leave uncertainty and formal acceptance to the reviewed analysis.

Use the summary and both matching output files as the completion record. Inspect coverage before interpreting the means. The tool and tests use generated data in this change. Method validation on actual matched material remains a separate step.

## Order of work for publication

1. **Recover acquisition and count provenance.** Bind the reported export to its experiment, plate, measurement slot, source plane or measured region, producer settings and exact observed footprint. Reconcile tile overlap and missing fields. Record the source and reason for each exclusion.
2. **Run a frozen feasibility comparison.** Admit an exact field pair or a fully reviewed well and slot. Replay it from the locked inputs and retain both counts, the signed and absolute difference, exclusion ledger and versioned run records. The analysis owner can prepare the figure and Methods from this replay. One pair establishes the comparison procedure and one descriptive difference. [Microscopy validation and bias control](https://rupress.org/jcb/article/218/5/1452/120908/Designing-a-rigorous-microscopy-experiment)
3. **Validate on representative held-out observations.** Freeze sampling, eligibility, experimental units, reference annotation and acceptable difference before inspecting evaluation results. Have independent, blinded reviewers annotate the shared footprint. Reference counts support count-error estimates. Object-level accuracy also needs complete reference object marks and a locked matching rule. Split calibration and evaluation by independent unit. Estimate agreement across the applicable sample and account for repeated observations within units. [Image-analysis validation metrics](https://doi.org/10.1038/s41592-023-02151-z) · [Experimental units in laboratory studies](https://doi.org/10.1371/journal.pbio.2005282) · [Agreement with repeated observations](https://doi.org/10.1080/10543400701329422)
4. **Assemble the review packet.** Report coverage and exclusions by unit and visit, paired-count and difference-versus-mean plots, observation counts and unit counts, and repeat-aware uncertainty where supported. Link figures to machine-readable source tables and record software, configuration, input and output identifiers in the private execution receipt. Keep public materials within the approved release scope. Run any identity or fate analysis separately with its own source binding and independent same-object evidence.
