"""Exercise the workstation output boundary without installing anything."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify_installed_workstation.sh"
REFUSAL = "Choose a new output directory outside the Git checkout."
SENTINEL_STATUS = 73


class InstalledWorkstationGuardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="tmem-workstation-")
        self.addCleanup(temporary.cleanup)
        self.outside = Path(temporary.name).resolve()
        self.checkout = self.outside / "Fixture Checkout"
        self.nested = self.checkout / "parent with spaces"
        self.nested.mkdir(parents=True)
        self.script = self.checkout / "scripts/verify_installed_workstation.sh"
        self.script.parent.mkdir()
        shutil.copyfile(SCRIPT, self.script)
        self.marker = self.outside / "installer-called"
        sentinel = self.outside / "sentinel python"
        sentinel.write_text(
            '#!/bin/bash\nprintf "%s\\n" "$@" > "$TMEM_TEST_INSTALL_MARKER"\nexit 73\n',
            encoding="utf-8",
        )
        sentinel.chmod(0o700)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            TMEM_PYTHON=str(sentinel),
            TMEM_TEST_INSTALL_MARKER=str(self.marker),
        )
        self.git("init", "-q", "--template=")
        (self.checkout / "pyproject.toml").write_text("# archive fixture\n", encoding="utf-8")
        (self.checkout / "README.md").write_text("Archive fixture\n", encoding="utf-8")
        (self.checkout / "src").mkdir()
        (self.checkout / "src" / "placeholder.py").touch()
        self.git("add", "--", "README.md", "pyproject.toml", "src")
        self.git(
            "-c", "user.name=Workstation Guard Test", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", "Add archive fixture",
        )

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.checkout, env=self.env,
            capture_output=True, text=True, timeout=15, check=True,
        ).stdout.strip()

    def run_script(self, output):
        return subprocess.run(
            ["bash", str(self.script), str(output)], cwd=self.outside, env=self.env,
            capture_output=True, text=True, timeout=15, check=False,
        )

    def assert_refused(self, output):
        existed = output.exists()
        result = self.run_script(output)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(result.stderr.strip(), REFUSAL)
        self.assertFalse(self.marker.exists())
        self.assertEqual(output.exists(), existed)
        self.assertFalse((output / "SOURCE_COMMIT.txt").exists())

    def test_refuses_new_child_of_checkout(self):
        self.assert_refused(self.checkout / "attempt")

    def test_refuses_new_child_of_nested_parent_with_spaces(self):
        self.assert_refused(self.nested / "attempt")

    def test_refuses_existing_checkout_root(self):
        self.assert_refused(self.checkout)

    def test_refuses_symbolic_alias_to_checkout_parent(self):
        alias = self.outside / "symbolic checkout"
        alias.symlink_to(self.checkout, target_is_directory=True)
        self.assert_refused(alias / self.nested.name / "attempt")
        self.assertFalse((self.nested / "attempt").exists())

    def assert_reaches_installer(self, output):
        result = self.run_script(output)
        self.assertEqual(result.returncode, SENTINEL_STATUS, result.stdout + result.stderr)
        self.assertEqual(self.marker.read_text(encoding="utf-8").splitlines(), [
            "-m", "venv", str(output / "venv"),
        ])
        self.assertEqual(
            (output / "SOURCE_COMMIT.txt").read_text(encoding="utf-8").strip(),
            self.git("rev-parse", "HEAD"),
        )
        self.assertTrue((output / "source" / "README.md").is_file())

    def test_case_variant_refuses_alias_and_allows_distinct_sibling(self):
        variant = self.checkout.with_name(self.checkout.name.lower())
        try:
            is_alias = variant.samefile(self.checkout)
        except FileNotFoundError:
            is_alias = False

        if is_alias:
            self.assert_refused(variant / self.nested.name / "attempt")
            self.assertFalse((self.nested / "attempt").exists())
        else:
            variant.mkdir()
            self.assertFalse(variant.samefile(self.checkout))
            self.assert_reaches_installer(variant / "attempt")

    def test_allows_new_distinct_sibling_with_same_name_prefix(self):
        output = self.outside / f"{self.checkout.name} external smoke"
        self.assert_reaches_installer(output)
