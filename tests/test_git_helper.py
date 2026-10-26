"""
git_helper unit tests — uses real temporary git repositories.
Skips gracefully when git is not installed.
Run: python tests/test_git_helper.py
"""
import os
import sys
import shutil
import subprocess
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import git_helper


def _git_available():
    try:
        r = subprocess.run(["git", "--version"], capture_output=True, timeout=5)
        return r.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def _run_git(*args, cwd):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    r = subprocess.run(["git"] + list(args), capture_output=True, cwd=cwd,
                        timeout=30, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.decode(errors='replace')}")
    return r.stdout.decode("utf-8", errors="replace").strip()


@unittest.skipUnless(_git_available(), "git not installed")
class TestGitHelper(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="xmldev_git_test_")
        _run_git("init", cwd=self.tmpdir)
        _run_git("config", "user.name", "Test", cwd=self.tmpdir)
        _run_git("config", "user.email", "test@local", cwd=self.tmpdir)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _commit(self, files, msg="commit"):
        for name, content in files.items():
            fpath = os.path.join(self.tmpdir, name.replace("/", os.sep))
            os.makedirs(os.path.dirname(fpath), exist_ok=True)
            if isinstance(content, bytes):
                with open(fpath, "wb") as f:
                    f.write(content)
            else:
                with open(fpath, "w", encoding="utf-8") as f:
                    f.write(content)
            _run_git("add", name, cwd=self.tmpdir)
        _run_git("commit", "-m", msg, cwd=self.tmpdir)

    # ── get_repo_info ────────────────────────────────────────────────────

    def test_repo_info_root(self):
        self._commit({"a.xml": "<x/>"})
        info = git_helper.get_repo_info(self.tmpdir)
        self.assertIsNotNone(info)
        self.assertEqual(info["prefix"], "")

    def test_repo_info_subdir(self):
        subdir = os.path.join(self.tmpdir, "sub")
        os.makedirs(subdir)
        self._commit({"sub/a.xml": "<x/>"})
        info = git_helper.get_repo_info(subdir)
        self.assertIsNotNone(info)
        self.assertIn("sub", info["prefix"])

    def test_repo_info_non_repo(self):
        plain = tempfile.mkdtemp(prefix="xmldev_noGit_")
        try:
            self.assertIsNone(git_helper.get_repo_info(plain))
        finally:
            shutil.rmtree(plain, ignore_errors=True)

    # ── get_modified_files ───────────────────────────────────────────────

    def test_modified_files(self):
        self._commit({"items.xml": "<a/>"})
        with open(os.path.join(self.tmpdir, "items.xml"), "w") as f:
            f.write("<b/>")
        mods = git_helper.get_modified_files(self.tmpdir)
        names = [m["name"] for m in mods]
        self.assertIn("items.xml", names)
        self.assertEqual(mods[0]["status"], "modified")

    def test_untracked_files_shown_as_added(self):
        self._commit({"a.xml": "<a/>"})
        with open(os.path.join(self.tmpdir, "new.xml"), "w") as f:
            f.write("<new/>")
        mods = git_helper.get_modified_files(self.tmpdir)
        names = {m["name"]: m["status"] for m in mods}
        self.assertEqual(names.get("new.xml"), "added")

    def test_deleted_file(self):
        self._commit({"del.xml": "<x/>"})
        os.remove(os.path.join(self.tmpdir, "del.xml"))
        mods = git_helper.get_modified_files(self.tmpdir)
        names = {m["name"]: m["status"] for m in mods}
        self.assertEqual(names.get("del.xml"), "deleted")

    def test_non_xml_ignored(self):
        self._commit({"readme.txt": "hi"})
        with open(os.path.join(self.tmpdir, "readme.txt"), "w") as f:
            f.write("changed")
        mods = git_helper.get_modified_files(self.tmpdir)
        names = [m["name"] for m in mods]
        self.assertNotIn("readme.txt", names)

    # ── Chinese filenames ────────────────────────────────────────────────

    def test_chinese_filename(self):
        self._commit({"物品表.xml": "<items/>"})
        with open(os.path.join(self.tmpdir, "物品表.xml"), "w", encoding="utf-8") as f:
            f.write("<items changed/>")
        mods = git_helper.get_modified_files(self.tmpdir)
        names = [m["name"] for m in mods]
        self.assertIn("物品表.xml", names)

    # ── Binary content round-trip ────────────────────────────────────────

    def test_binary_roundtrip(self):
        blob = b"\x00\x01\x02\xff" * 100
        self._commit({"data.xlsx": blob})
        raw = git_helper.get_base_content_raw(os.path.join(self.tmpdir, "data.xlsx"))
        self.assertEqual(raw, blob)

    # ── get_file_at_revision_raw ─────────────────────────────────────────

    def test_file_at_revision(self):
        self._commit({"items.xml": "<v1/>"}, msg="v1")
        sha1 = _run_git("rev-parse", "HEAD", cwd=self.tmpdir)
        self._commit({"items.xml": "<v2/>"}, msg="v2")
        raw = git_helper.get_file_at_revision_raw(
            os.path.join(self.tmpdir, "items.xml"), sha1)
        self.assertIn(b"<v1/>", raw)

    # ── get_log ──────────────────────────────────────────────────────────

    def test_log(self):
        self._commit({"items.xml": "<a/>"}, msg="first")
        self._commit({"items.xml": "<b/>"}, msg="second")
        entries = git_helper.get_log(os.path.join(self.tmpdir, "items.xml"), limit=10)
        self.assertGreaterEqual(len(entries), 2)
        self.assertEqual(entries[0]["message"], "second")
        self.assertTrue(len(entries[0]["revision"]) >= 7)
        self.assertIn("label", entries[0])

    # ── get_dir_log ──────────────────────────────────────────────────────

    def test_dir_log(self):
        self._commit({"a.xml": "<a/>"}, msg="init")
        entries = git_helper.get_dir_log(self.tmpdir, limit=5)
        self.assertGreaterEqual(len(entries), 1)

    # ── get_changed_files_between_revisions ──────────────────────────────

    def test_changed_files_between_revisions(self):
        self._commit({"items.xml": "<v1/>"}, msg="v1")
        sha1 = _run_git("rev-parse", "HEAD", cwd=self.tmpdir)
        self._commit({"items.xml": "<v2/>", "other.xml": "<new/>"}, msg="v2")
        sha2 = _run_git("rev-parse", "HEAD", cwd=self.tmpdir)
        changed = git_helper.get_changed_files_between_revisions(self.tmpdir, sha1, sha2)
        names = [c["name"] for c in changed]
        self.assertIn("items.xml", names)
        self.assertIn("other.xml", names)

    # ── parse_revision validation ────────────────────────────────────────

    def test_parse_revision_valid(self):
        self.assertEqual(git_helper.parse_revision("abc1234"), "abc1234")
        self.assertEqual(git_helper.parse_revision("0" * 40), "0" * 40)

    def test_parse_revision_rejects_injection(self):
        with self.assertRaises(ValueError):
            git_helper.parse_revision("--output=x")
        with self.assertRaises(ValueError):
            git_helper.parse_revision("HEAD~1")
        with self.assertRaises(ValueError):
            git_helper.parse_revision("ab")  # too short

    # ── revision_label ───────────────────────────────────────────────────

    def test_revision_label(self):
        self.assertEqual(git_helper.revision_label({"revision": "abc1234567890"}), "abc1234")
        self.assertEqual(git_helper.revision_label({"revision": "short"}), "short")

    # ── Empty repo (no commits) ──────────────────────────────────────────

    def test_empty_repo(self):
        empty = tempfile.mkdtemp(prefix="xmldev_empty_git_")
        try:
            _run_git("init", cwd=empty)
            self.assertEqual(git_helper.get_modified_files(empty), [])
            self.assertEqual(git_helper.get_dir_log(empty), [])
        finally:
            shutil.rmtree(empty, ignore_errors=True)

    # ── Conflicted files ─────────────────────────────────────────────────

    def test_conflicted_files(self):
        self._commit({"items.xml": "<base/>"}, msg="base")
        _run_git("checkout", "-b", "branch_a", cwd=self.tmpdir)
        self._commit({"items.xml": "<branch_a/>"}, msg="a")
        _run_git("checkout", "master", cwd=self.tmpdir)
        self._commit({"items.xml": "<master/>"}, msg="m")
        try:
            _run_git("merge", "branch_a", cwd=self.tmpdir)
        except RuntimeError:
            pass  # merge conflict expected
        conflicts = git_helper.get_conflicted_files(self.tmpdir)
        rel = [os.path.basename(c) for c in conflicts]
        self.assertIn("items.xml", rel)


if __name__ == "__main__":
    unittest.main(verbosity=2)
