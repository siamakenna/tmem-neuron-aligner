"""Exercise the source-only release command with invented Git repositories."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify_source_only_release.py"
SOURCE = "src/example.py"
SEED = b"# initial generated example\n"
STAGED = b"# staged generated example\n"


def row(name, raw):
    return f"{hashlib.sha256(raw).hexdigest()}  {name}\n".encode()


class ReleaseFixture:
    def __init__(self, parent):
        self.repo = parent / "checkout"
        self.repo.mkdir()
        self.allowlist = parent / "reviewed.sha256"
        self.env = {key: val for key, val in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="Generated Fixture",
            GIT_COMMITTER_NAME="Generated Fixture",
            GIT_AUTHOR_EMAIL="fixture@example.invalid",
            GIT_COMMITTER_EMAIL="fixture@example.invalid",
        )
        self.git("init", "--quiet", "--template=")
        self.stage(SOURCE, SEED)
        self.git("commit", "--quiet", "-m", "Generate test seed")

    def git(self, *args, raw=None):
        return subprocess.run(
            ["git", *args],
            cwd=self.repo,
            env=self.env,
            input=raw,
            capture_output=True,
            check=True,
            timeout=15,
        ).stdout

    def stage(self, name, raw):
        target = self.repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        self.git("add", "--", name)

    def verify(self, manifest=None, *, cwd=None):
        if manifest is not None:
            self.allowlist.write_bytes(manifest)
        return subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT), "--allowlist", str(self.allowlist)],
            cwd=self.repo if cwd is None else cwd,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )


@pytest.fixture
def release(tmp_path):
    return ReleaseFixture(tmp_path)


def assert_refused(result, reason):
    assert result.returncode == 1, result
    assert result.stdout == ""
    assert "Source-only release refused:" in result.stderr
    assert reason in result.stderr


def test_checks_staged_bytes_and_leaves_index_and_worktree_unchanged(release):
    added_name = "tests/fixtures/generated_counts.csv"
    added = b"generated_cell,count\nfixture_1,0\n"
    release.stage(SOURCE, STAGED)
    release.stage(added_name, added)
    # These unstaged bytes are deliberately not what the allowlist approves.
    newer = b"# unmatched worktree draft\n"
    (release.repo / SOURCE).write_bytes(newer)
    before = (release.repo / ".git/index").read_bytes()
    result = release.verify(row(SOURCE, STAGED) + row(added_name, added), cwd=release.repo / "src")
    assert result.returncode == 0, result
    assert "Verified 2 staged source path(s)" in result.stdout
    assert result.stderr == ""
    assert (release.repo / ".git/index").read_bytes() == before
    assert (release.repo / SOURCE).read_bytes() == newer
    assert release.git("show", f":{SOURCE}") == STAGED


def test_refuses_worktree_digest_instead_of_staged_digest(release):
    release.stage(SOURCE, STAGED)
    (release.repo / SOURCE).write_bytes(SEED)
    assert_refused(release.verify(row(SOURCE, SEED)), "Staged SHA-256 differs")


@pytest.mark.parametrize("case", ["extra", "missing"])
def test_requires_exact_path_set(release, case):
    other = "docs/notes.md"
    release.stage(SOURCE, STAGED)
    manifest = row(SOURCE, STAGED)
    if case == "extra":
        release.stage(other, STAGED)
    else:
        manifest += row(other, STAGED)
    assert_refused(release.verify(manifest), "Staged paths differ from allowlist")


def test_refuses_empty_index(release):
    assert_refused(release.verify(row(SOURCE, SEED)), "No staged changes")


@pytest.mark.parametrize(
    ("manifest", "reason"),
    [
        (row(SOURCE, SEED) * 2, "Duplicate allowlist path"),
        (row(SOURCE, SEED).replace(b"  ", b" "), "Expected allowlist rows"),
        (row("../wrong.py", SEED), "canonical, repository-relative"),
        (row("/example.py", SEED), "canonical, repository-relative"),
        (row("src/./example.py", SEED), "canonical, repository-relative"),
        (row("src\\example.py", SEED), "canonical, repository-relative"),
        (row("src/tab\tname.py", SEED), "Expected allowlist rows"),
        (b"", "nonempty UTF-8 allowlist"),
        (b"x" * (64 * 1024 + 1), "bounded regular allowlist"),
        (b"\xff", "regular UTF-8 allowlist"),
    ],
)
def test_refuses_malformed_allowlist(release, manifest, reason):
    assert_refused(release.verify(manifest), reason)


@pytest.mark.parametrize("kind", ["absent", "directory", "symlink", "fifo"])
def test_requires_regular_allowlist_file_without_following_links(release, kind):
    release.stage(SOURCE, STAGED)
    if kind == "directory":
        release.allowlist.mkdir()
    elif kind == "symlink":
        target = release.allowlist.with_suffix(".target")
        target.write_bytes(row(SOURCE, STAGED))
        release.allowlist.symlink_to(target)
    elif kind == "fifo":
        os.mkfifo(release.allowlist)
    result = release.verify()
    assert_refused(result, "allowlist file")


@pytest.mark.parametrize(
    ("name", "raw", "reason"),
    [
        ("notebooks/example.ipynb", b"{}", "Unsupported source type or namespace"),
        ("assets/example.png", b"fake image", "Unsupported source type or namespace"),
        ("outputs/preview.py", STAGED, "Private or generated path"),
        ("runs/temporary.json", b"{}", "Unsupported source type or namespace"),
        ("src/config.env", STAGED, "Private or generated path"),
        (SOURCE, b"x\0x", "Invalid or binary staged blob"),
        (SOURCE, b"\xff", "not UTF-8"),
        (SOURCE, b"x" * (256 * 1024 + 1), "256 KiB source limit"),
    ],
)
def test_refuses_unsafe_staged_content_even_when_digest_is_approved(release, name, raw, reason):
    release.stage(name, raw)
    assert_refused(release.verify(row(name, raw)), reason)


@pytest.mark.parametrize("kind", ["credential", "locator"])
def test_redacts_invented_secret_or_machine_path(release, kind):
    if kind == "credential":
        sensitive = "gh" + "p_" + "x" * 24
        reason = "Credential-like text"
    else:
        sensitive = "/" + "Users/" + "GeneratedFixture/keep-private"
        reason = "Personal machine locator"
    raw = f"# {sensitive}\n".encode()
    release.stage(SOURCE, raw)
    result = release.verify(row(SOURCE, raw))
    assert_refused(result, reason)
    assert sensitive not in result.stdout + result.stderr


def test_refuses_staged_symlink_instead_of_reading_target(release):
    dest = release.repo / "src/linked.py"
    dest.symlink_to("example.py")
    release.git("add", "--", "src/linked.py")
    assert_refused(release.verify(row("src/linked.py", b"example.py")), "regular Git blob")


def test_refuses_staged_submodule_mode(release):
    commit = release.git("rev-parse", "HEAD").strip().decode()
    name = "src/module.py"
    release.git("update-index", "--add", "--cacheinfo", f"160000,{commit},{name}")
    assert_refused(release.verify(row(name, b"")), "regular Git blob")


def test_refuses_staged_deletion(release):
    release.git("rm", "--quiet", "--", SOURCE)
    assert_refused(release.verify(row(SOURCE, SEED)), "additions or modifications")


def test_refuses_unmerged_stage_entries(release):
    oid = release.git("hash-object", "-w", "--stdin", raw=STAGED).strip().decode()
    entries = f"0 {'0' * len(oid)}\t{SOURCE}\n100644 {oid} 2\t{SOURCE}\n"
    release.git("update-index", "--index-info", raw=entries.encode())
    assert_refused(release.verify(row(SOURCE, STAGED)), "additions or modifications")


def test_refuses_invocation_outside_git(release):
    result = release.verify(row(SOURCE, SEED), cwd=release.allowlist.parent)
    assert_refused(result, "Git could not inspect a repository")
