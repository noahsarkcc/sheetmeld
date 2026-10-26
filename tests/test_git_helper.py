"""
git_helper unit tests — uses real temporary git repositories.
Skips gracefully when git is not installed.
Run: python tests/test_git_helper.py
"""
import os
import sys
import shutil
import stat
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


def _rmtree(path):
    """Remove a temp tree, including git's read-only object files.

    ``shutil.rmtree(..., ignore_errors=True)`` silently leaves such trees
    behind on Windows, so every test run would leak directories into %TEMP%.
    """
    def _force(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_force)
    else:
        shutil.rmtree(path, onerror=_force)


def _short_path(path):
    """Windows 8.3 short form of *path*; returns *path* unchanged elsewhere
    (or when the volume has short names disabled)."""
    if os.name != "nt":
        return path
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, len(buf))
    return buf.value if 0 < n < len(buf) else path


@unittest.skipUnless(_git_available(), "git not installed")
class TestGitHelper(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="xmldev_git_test_")
        _run_git("init", cwd=self.tmpdir)
        _run_git("config", "user.name", "Test", cwd=self.tmpdir)
        _run_git("config", "user.email", "test@local", cwd=self.tmpdir)

    def tearDown(self):
        _rmtree(self.tmpdir)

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
            _rmtree(plain)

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
            _rmtree(empty)

    # ── Conflicted files ─────────────────────────────────────────────────

    def _make_conflict(self, relpath):
        """Commit *relpath* on two branches and leave the repo mid-merge."""
        self._commit({relpath: "<base/>"}, msg="base")
        main = _run_git("rev-parse", "--abbrev-ref", "HEAD", cwd=self.tmpdir)
        _run_git("checkout", "-b", "branch_a", cwd=self.tmpdir)
        self._commit({relpath: "<branch_a/>"}, msg="a")
        _run_git("checkout", main, cwd=self.tmpdir)
        self._commit({relpath: "<main/>"}, msg="m")
        try:
            _run_git("merge", "branch_a", cwd=self.tmpdir)
        except RuntimeError:
            pass  # merge conflict expected

    def test_conflicted_files(self):
        self._make_conflict("items.xml")
        conflicts = git_helper.get_conflicted_files(self.tmpdir)
        rel = [os.path.basename(c) for c in conflicts]
        self.assertIn("items.xml", rel)

    # ── Workspace is a subdirectory of the repository ────────────────────
    # `git status` reports paths relative to the repository root. Names and
    # paths handed to the rest of the app must be relative to / rooted at the
    # workspace, otherwise "config/xml/" ends up in the path twice.

    def _write(self, relpath, content):
        with open(os.path.join(self.tmpdir, relpath.replace("/", os.sep)),
                  "w", encoding="utf-8") as f:
            f.write(content)

    def _subdir_repo(self):
        """Commit files in several places; return the workspace (config/xml)."""
        self._commit({
            "root.xml": "<root/>",
            "config/xml/items.xml": "<v1/>",
            "config/xml/deep/skills.xml": "<s1/>",
            "config/other/outside.xml": "<o1/>",
        }, msg="v1")
        return os.path.join(self.tmpdir, "config", "xml")

    def test_workspace_relative(self):
        rel = git_helper._workspace_relative
        self.assertEqual(rel("a/b.xml", ""), "a/b.xml")
        self.assertEqual(rel("config/xml/a.xml", "config/xml/"), "a.xml")
        self.assertEqual(rel("Config/XML/a.xml", "config/xml/"), "a.xml")  # case-insensitive FS
        self.assertIsNone(rel("config/other/a.xml", "config/xml/"))

    def test_modified_files_subdir_workspace(self):
        sub = self._subdir_repo()
        for rel in ("root.xml", "config/xml/items.xml",
                    "config/xml/deep/skills.xml", "config/other/outside.xml"):
            self._write(rel, "<changed/>")
        self._write("config/xml/new.xml", "<new/>")
        mods = {m["name"]: m for m in git_helper.get_modified_files(sub)}
        # only the workspace's own files, named relative to it
        self.assertEqual(sorted(mods), ["deep/skills.xml", "items.xml", "new.xml"])
        self.assertEqual(mods["new.xml"]["status"], "added")
        for name, m in mods.items():
            expected = os.path.join(sub, name.replace("/", os.sep))
            self.assertEqual(os.path.normcase(m["path"]), os.path.normcase(expected))
            self.assertTrue(os.path.isfile(m["path"]), m["path"])

    def test_deleted_file_subdir_workspace(self):
        sub = self._subdir_repo()
        os.remove(os.path.join(sub, "items.xml"))
        mods = git_helper.get_modified_files(sub)
        self.assertEqual([(m["name"], m["status"]) for m in mods],
                         [("items.xml", "deleted")])

    def test_base_content_subdir_workspace(self):
        sub = self._subdir_repo()
        self._write("config/xml/items.xml", "<v2/>")
        (mod,) = git_helper.get_modified_files(sub)
        self.assertEqual(git_helper.get_base_content_raw(mod["path"]), b"<v1/>")

    def test_conflicted_files_subdir_workspace(self):
        self._make_conflict("config/xml/items.xml")
        sub = os.path.join(self.tmpdir, "config", "xml")
        conflicts = git_helper.get_conflicted_files(sub)
        self.assertEqual([os.path.normcase(c) for c in conflicts],
                         [os.path.normcase(os.path.join(sub, "items.xml"))])

    def test_changed_files_between_revisions_subdir_workspace(self):
        sub = self._subdir_repo()
        sha1 = _run_git("rev-parse", "HEAD", cwd=self.tmpdir)
        self._commit({"root.xml": "<root2/>", "config/xml/items.xml": "<v2/>",
                      "config/other/outside.xml": "<o2/>"}, msg="v2")
        sha2 = _run_git("rev-parse", "HEAD", cwd=self.tmpdir)
        changed = git_helper.get_changed_files_between_revisions(sub, sha1, sha2)
        self.assertEqual([c["name"] for c in changed], ["items.xml"])
        self.assertTrue(os.path.isfile(changed[0]["path"]))

    def test_logs_subdir_workspace(self):
        sub = self._subdir_repo()
        self._commit({"root.xml": "<root2/>"}, msg="root only")
        self._commit({"config/xml/items.xml": "<v2/>"}, msg="items")
        self.assertEqual([e["message"] for e in git_helper.get_dir_log(sub)],
                         ["items", "v1"])
        self.assertEqual(
            [e["message"] for e in git_helper.get_log(os.path.join(sub, "items.xml"))],
            ["items", "v1"])

    # ── get_file_at_revision_raw edge cases ──────────────────────────────

    def test_file_at_revision_directory_removed(self):
        """The folder is gone from the working tree: git runs from an ancestor."""
        self._commit({"gone/a/b/items.xml": "<v1/>"}, msg="v1")
        sha = _run_git("rev-parse", "HEAD", cwd=self.tmpdir)
        shutil.rmtree(os.path.join(self.tmpdir, "gone"))
        raw = git_helper.get_file_at_revision_raw(
            os.path.join(self.tmpdir, "gone", "a", "b", "items.xml"), sha)
        self.assertEqual(raw, b"<v1/>")

    def test_file_at_revision_missing(self):
        self._commit({"a.xml": "<a/>"})
        self.assertIsNone(git_helper.get_file_at_revision_raw(
            os.path.join(self.tmpdir, "nope.xml"), "HEAD"))
        self.assertIsNone(git_helper.get_file_at_revision_raw(
            os.path.join(self.tmpdir, "a.xml"), "0" * 40))

    def test_file_at_revision_outside_repo(self):
        plain = tempfile.mkdtemp(prefix="xmldev_noGit_")
        try:
            self.assertIsNone(git_helper.get_file_at_revision_raw(
                os.path.join(plain, "a.xml"), "HEAD"))
        finally:
            _rmtree(plain)

    # ── Windows 8.3 short paths ──────────────────────────────────────────

    @unittest.skipUnless(os.name == "nt", "8.3 short names only exist on Windows")
    def test_short_path_workspace(self):
        """CI runners hand out 8.3 temp paths (RUNNER~1). Git reports the long
        form, so nothing may depend on the two spellings matching."""
        long_ws = os.path.join(self.tmpdir, "a_rather_long_workspace_dir")
        self._commit({"a_rather_long_workspace_dir/items.xml": "<v1/>"}, msg="v1")
        sha = _run_git("rev-parse", "HEAD", cwd=self.tmpdir)
        short_ws = _short_path(long_ws)
        if os.path.normcase(short_ws) == os.path.normcase(long_ws):
            self.skipTest("8.3 short names are disabled on this volume")
        self._write("a_rather_long_workspace_dir/items.xml", "<v2/>")

        item = os.path.join(short_ws, "items.xml")
        self.assertEqual(git_helper.get_file_at_revision_raw(item, sha), b"<v1/>")
        self.assertEqual(git_helper.get_base_content_raw(item), b"<v1/>")
        mods = git_helper.get_modified_files(short_ws)
        self.assertEqual([m["name"] for m in mods], ["items.xml"])
        self.assertTrue(os.path.isfile(mods[0]["path"]))

    @unittest.skipUnless(os.name == "nt", "case-insensitive paths are a Windows thing")
    def test_workspace_path_with_different_case(self):
        sub = self._subdir_repo()
        self._write("config/xml/items.xml", "<v2/>")
        upper = os.path.join(self.tmpdir, "CONFIG", "XML")
        self.assertTrue(os.path.isdir(upper))
        mods = git_helper.get_modified_files(upper)
        self.assertEqual([m["name"] for m in mods], ["items.xml"])
        self.assertEqual(
            git_helper.get_base_content_raw(os.path.join(upper, "items.xml")),
            b"<v1/>")


if __name__ == "__main__":
    unittest.main(verbosity=2)
