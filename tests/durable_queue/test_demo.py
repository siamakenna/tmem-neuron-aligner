"""GENERATED integration test through the real queue and imported measurements."""
import hashlib
import tempfile
from pathlib import Path
import unittest

from tools.durable_queue.demo import ROOT, prepare
from tools.durable_queue.queue import Queue


class IntegrationFixture(unittest.TestCase):
    def test_production_measurement_roundtrip_and_noop_resume(self):
        (ROOT / ".tmem-work").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / ".tmem-work") as directory:
            workspace = Path(directory)
            manifest = prepare(workspace)
            queue = Queue(manifest, workspace / "queue")
            first = queue.run("generated-measurement", execute=True)
            self.assertEqual(first["status"], "SUCCEEDED", first)
            output = workspace / "output" / "MEASUREMENTS.json"
            before = (output.stat().st_mtime_ns, hashlib.sha256(output.read_bytes()).hexdigest())
            resumed = queue.run("generated-measurement", execute=True)
            self.assertTrue(resumed.get("reused"), resumed)
            self.assertEqual(before, (output.stat().st_mtime_ns, hashlib.sha256(output.read_bytes()).hexdigest()))


if __name__ == "__main__":
    unittest.main()
