"""Generated contracts for comparing counts on identical reviewed well footprints."""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).with_name("well_count_agreement.py")
REPORTED_HEADER = ("well", "slot", "status", "count", "footprint_sha256", "object_rule", "edge_rule")
PIPELINE_HEADER = ("well", "slot", "field_id", "status", "count", "footprint_sha256", "object_rule", "edge_rule")
OBJECT_RULE = "generated_nuclear_objects"
EDGE_RULE = "generated_half_open_centroid"


def digest(value):
    return hashlib.sha256(value).hexdigest()


def fingerprint(label):
    return digest(label.encode("utf-8"))


def reviewed_group(well, slot, field_names, *, assembly=False, unit="generated-unit-1"):
    fields = [{"field_id": field, "footprint_sha256": fingerprint(f"{well}-{slot}-{field}")}
              for field in field_names]
    return {
        "well": well,
        "slot": slot,
        "experimental_unit": unit,
        "scope_review_ref": f"generated scope review for {well}, {slot}",
        "object_rule": OBJECT_RULE,
        "edge_rule": EDGE_RULE,
        "reported_footprint_sha256": (
            fields[0]["footprint_sha256"] if assembly else fingerprint(f"reported-{well}-{slot}")
        ),
        "aggregation_rule": "one_assembled_region" if assembly else "sum_nonoverlapping_fields",
        "fields": fields,
    }


def method_status(value):
    return "observed_empty" if value == 0 else "observed"


def reported(group, count, status=None):
    return [
        group["well"], group["slot"], status or method_status(count), count,
        group["reported_footprint_sha256"], group["object_rule"], group["edge_rule"],
    ]


def pipeline(group, index, count, status=None):
    field = group["fields"][index]
    return [
        group["well"], group["slot"], field["field_id"], status or method_status(count), count,
        field["footprint_sha256"], group["object_rule"], group["edge_rule"],
    ]


class WellCountAgreementTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory(prefix="generated-well-agreement-")
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.manifest = self.root / "reviewed.json"
        self.reported_csv = self.root / "reported.csv"
        self.pipeline_csv = self.root / "pipeline.csv"
        self.output = self.root / "results"

    def write_csv(self, path, header, rows):
        with path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(header)
            writer.writerows(rows)

    def prepare(self, groups, external, internal):
        self.write_csv(self.reported_csv, REPORTED_HEADER, external)
        self.write_csv(self.pipeline_csv, PIPELINE_HEADER, internal)
        self.manifest.write_text(json.dumps({
            "schema": "tmem.well_count_agreement.v1",
            "inputs": {
                "reported": {"path": self.reported_csv.name, "sha256": digest(self.reported_csv.read_bytes())},
                "pipeline": {"path": self.pipeline_csv.name, "sha256": digest(self.pipeline_csv.read_bytes())},
            },
            "wells": groups,
        }), encoding="utf-8")

    def invoke(self, *, output=None, manifest_hash=None, code=0):
        folder = output or self.output
        result = subprocess.run([
            sys.executable, "-I", "-S", "-B", str(TOOL),
            "--manifest", str(self.manifest),
            "--manifest-sha256", manifest_hash or digest(self.manifest.read_bytes()),
            "--output", str(folder),
        ], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        if code == 0:
            with (folder / "pair_ledger.csv").open(newline="") as stream:
                rows = list(csv.DictReader(stream))
            return rows, json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        return result

    def test_complete_disjoint_fields_and_exact_assembled_zero_replay(self):
        a = reviewed_group("well-a", "slot-1", ["left", "right"])
        b = reviewed_group("well-a", "slot-2", ["whole"], assembly=True)
        self.prepare([a, b], [reported(a, 7), reported(b, 0)],
                     [pipeline(a, 0, 4), pipeline(a, 1, 5), pipeline(b, 0, 0)])
        rows, summary = self.invoke()
        self.assertEqual(summary["matched"], 2)
        self.assertEqual(summary["matched_experimental_units"], 1)
        self.assertEqual(summary["mean_signed_difference"], 1)
        self.assertEqual(summary["mean_absolute_difference"], 1)
        self.assertEqual([row["signed_difference"] for row in rows], ["2", "0"])
        self.assertEqual([row["paired_mean_count"] for row in rows], ["8", "0"])
        self.assertEqual(rows[1]["reported_count"], "0")
        self.assertEqual(rows[1]["pipeline_count"], "0")
        replay = self.root / "replay"
        self.invoke(output=replay)
        for file in ("pair_ledger.csv", "experimental_unit_ledger.csv", "summary.json"):
            self.assertEqual((replay / file).read_bytes(), (self.output / file).read_bytes())
        for name, expected in summary["output_sha256"].items():
            self.assertEqual(digest((self.output / name).read_bytes()), expected)

    def test_equal_unit_weight_sensitivity_preserves_repeat_denominators(self):
        a = reviewed_group("well-a", "slot-1", ["whole"], assembly=True)
        b = reviewed_group("well-a", "slot-2", ["whole"], assembly=True)
        c = reviewed_group("well-b", "slot-1", ["whole"], assembly=True, unit="generated-unit-2")
        d = reviewed_group("well-c", "slot-1", ["whole"], assembly=True, unit="generated-unit-3")
        self.prepare([a, b, c, d], [reported(row, 5) for row in (a, b, c, d)],
                     [pipeline(a, 0, 13), pipeline(b, 0, 9), pipeline(c, 0, 3)])
        _, summary = self.invoke()
        self.assertAlmostEqual(summary["mean_signed_difference"], 10 / 3)
        self.assertAlmostEqual(summary["mean_absolute_difference"], 14 / 3)
        self.assertEqual(summary["mean_signed_difference_equal_unit_weight"], 2)
        self.assertEqual(summary["mean_absolute_difference_equal_unit_weight"], 4)
        self.assertEqual(summary["reviewed_experimental_units"], 3)
        self.assertEqual(summary["matched_experimental_units"], 2)
        with (self.output / "experimental_unit_ledger.csv").open(newline="") as stream:
            units = list(csv.DictReader(stream))
        self.assertEqual([row["matched_well_slots"] for row in units], ["2", "1", "0"])
        self.assertEqual(units[-1]["mean_signed_difference"], "")

    def test_expected_missing_failed_and_extra_are_excluded(self):
        a = reviewed_group("well-a", "slot-1", ["left", "right"])
        b = reviewed_group("well-b", "slot-1", ["one"])
        c = reviewed_group("well-c", "slot-1", ["one"])
        extra = pipeline(c, 0, 4)
        extra[2] = "unexpected"
        self.prepare([a, b, c], [reported(a, 0), reported(b, 2), reported(c, 4)],
                     [pipeline(a, 0, 0), pipeline(b, 0, "", "failed"), pipeline(c, 0, 4), extra])
        rows, summary = self.invoke()
        self.assertEqual(summary["matched"], 0)
        self.assertEqual(summary["excluded"], 3)
        self.assertIsNone(summary["mean_signed_difference"])
        self.assertIsNone(summary["mean_signed_difference_equal_unit_weight"])
        for row in rows:
            self.assertEqual(row["signed_difference"], "")
            self.assertEqual(row["pipeline_count"], "")
            self.assertTrue(row["exclusion_reasons"])

    def test_reported_and_pipeline_rules_or_footprint_mismatch(self):
        groups = [reviewed_group(well, "slot-1", ["one"]) for well in ("well-a", "well-b", "well-c")]
        external = [reported(group, 2) for group in groups]
        internal = [pipeline(group, 0, 2) for group in groups]
        external[0][4] = fingerprint("other reported footprint")
        internal[1][5] = fingerprint("other constituent")
        internal[2][-1] = "generated another rule"
        self.prepare(groups, external, internal)
        rows, summary = self.invoke()
        self.assertEqual(summary["matched"], 0)
        self.assertEqual(summary["excluded"], 3)
        self.assertTrue(all(row["exclusion_reasons"] for row in rows))

    def test_no_match_for_unreviewed_well_slot(self):
        a = reviewed_group("well-a", "slot-1", ["one"])
        b = reviewed_group("well-b", "slot-1", ["one"])
        self.prepare([a], [reported(a, 2), reported(b, 3)], [pipeline(a, 0, 2), pipeline(b, 0, 3)])
        rows, summary = self.invoke()
        self.assertEqual(summary["matched"], 1)
        self.assertEqual(summary["excluded"], 1)
        self.assertEqual([r["well"] for r in rows if r["status"] == "excluded"], ["well-b"])

    def test_repeated_field_footprint_is_not_a_reviewed_disjoint_sum(self):
        a = reviewed_group("well-a", "slot-1", ["one", "two"])
        a["fields"][1]["footprint_sha256"] = a["fields"][0]["footprint_sha256"]
        self.prepare([a], [reported(a, 1)], [pipeline(a, 0, 1), pipeline(a, 1, 1)])
        self.invoke(code=2)
        self.assertFalse(self.output.exists())

    def test_assembled_region_must_match_expected_footprint(self):
        a = reviewed_group("well-a", "slot-1", ["whole"], assembly=True)
        a["reported_footprint_sha256"] = fingerprint("generated distinct assembled region")
        self.prepare([a], [reported(a, 1)], [pipeline(a, 0, 1)])
        self.invoke(code=2)
        self.assertFalse(self.output.exists())

    def test_declared_zero_requires_observed_empty_status(self):
        a = reviewed_group("well-a", "slot-1", ["one"])
        self.prepare([a], [reported(a, 0, "observed")], [pipeline(a, 0, 1)])
        self.invoke(code=2)
        self.assertFalse(self.output.exists())

    def test_duplicate_observation_cannot_silently_choose_a_row(self):
        a = reviewed_group("well-a", "slot-1", ["one"])
        self.prepare([a], [reported(a, 2), reported(a, 2)],
                     [pipeline(a, 0, 2), pipeline(a, 0, 2)])
        rows, summary = self.invoke()
        self.assertEqual(summary["matched"], 0)
        self.assertEqual(summary["excluded"], 1)
        self.assertEqual(set(rows[0]["exclusion_reasons"].split("|")),
                         {"reported_duplicate", "pipeline_fields_duplicate"})

    def test_overwrite_and_stale_digests_are_refused(self):
        a = reviewed_group("well-a", "slot-1", ["one"])
        self.prepare([a], [reported(a, 2)], [pipeline(a, 0, 2)])
        self.invoke(manifest_hash="0" * 64, code=2)
        self.assertFalse(self.output.exists())
        self.invoke()
        original = (self.output / "pair_ledger.csv").read_bytes()
        self.invoke(code=2)
        self.assertEqual((self.output / "pair_ledger.csv").read_bytes(), original)
        with self.pipeline_csv.open("a", encoding="utf-8") as stream:
            stream.write("\n")
        fresh_output = self.root / "stale"
        self.invoke(output=fresh_output, code=2)
        self.assertFalse(fresh_output.exists())

    def test_manifest_cannot_escape_its_packet(self):
        a = reviewed_group("well-a", "slot-1", ["one"])
        self.prepare([a], [reported(a, 2)], [pipeline(a, 0, 2)])
        manifest = json.loads(self.manifest.read_text())
        manifest["inputs"]["pipeline"]["path"] = "../pipeline.csv"
        self.manifest.write_text(json.dumps(manifest), encoding="utf-8")
        self.invoke(code=2)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
