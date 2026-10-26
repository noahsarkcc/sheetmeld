"""
VCS dispatch API tests — Flask test client with real temporary git repo.
SVN detection is stubbed; git uses a real temp repo.
Run: python tests/test_vcs_api.py
"""
import os
import sys
import json
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server
import svn_helper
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
class TestVcsApi(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="xmldev_vcs_test_")
        # Create a git repo with one XML file
        _run_git("init", cwd=self.tmpdir)
        _run_git("config", "user.name", "Test", cwd=self.tmpdir)
        _run_git("config", "user.email", "test@local", cwd=self.tmpdir)
        fpath = os.path.join(self.tmpdir, "items.xml")
        with open(fpath, "w", encoding="utf-8") as f:
            f.write('<?xml version="1.0"?>\n'
                    '<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"'
                    ' xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">'
                    '<Worksheet ss:Name="Items"><Table>'
                    '<Row><Cell><Data ss:Type="String">ID</Data></Cell>'
                    '<Cell><Data ss:Type="String">Name</Data></Cell></Row>'
                    '<Row><Cell><Data ss:Type="String">1</Data></Cell>'
                    '<Cell><Data ss:Type="String">Apple</Data></Cell></Row>'
                    '</Table></Worksheet></Workbook>')
        _run_git("add", "items.xml", cwd=self.tmpdir)
        _run_git("commit", "-m", "init", cwd=self.tmpdir)

        # Temp config file
        self.config_path = os.path.join(self.tmpdir, "config.json")
        self.config_data = {
            "workspaces": [{"name": "test", "path": self.tmpdir}],
            "active_workspace": 0,
            "header_row": 1,
        }
        with open(self.config_path, "w") as f:
            json.dump(self.config_data, f)

        self.client = server.app.test_client()
        # Clear detection cache between tests
        server._vcs_detect_cache.clear()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        server._vcs_detect_cache.clear()

    class _ConfigPatch:
        """Context manager that patches CONFIG_PATH and resets _config cache."""
        def __init__(self, path):
            self.path = path
            self._p = None
        def __enter__(self):
            self._p = patch.object(server, "CONFIG_PATH", self.path)
            self._p.__enter__()
            server._config = None
            return self
        def __exit__(self, *args):
            server._config = None
            return self._p.__exit__(*args)

    def _cfg_patch(self):
        return self._ConfigPatch(self.config_path)

    # ── /api/config with both SVN and Git detected ───────────────────────

    def test_config_both_detected(self):
        """When both SVN and Git are detected, config returns both."""
        os.makedirs(os.path.join(self.tmpdir, ".svn"), exist_ok=True)
        with self._cfg_patch(), \
             patch.object(svn_helper, "is_available", return_value=True), \
             patch.object(svn_helper, "get_version", return_value="1.14.5"):
            r = self.client.get("/api/config")
        data = r.get_json()
        self.assertEqual(r.status_code, 200)
        self.assertIn("svn", data["vcs_detected"])
        self.assertIn("git", data["vcs_detected"])
        # Default should be svn when both present
        self.assertEqual(data["vcs"], "svn")
        self.assertTrue(data["svn_available"])
        self.assertTrue(data["git_available"])

    def test_config_git_only(self):
        """Git-only workspace returns git as active VCS."""
        with self._cfg_patch(), \
             patch.object(svn_helper, "is_available", return_value=False):
            r = self.client.get("/api/config")
        data = r.get_json()
        self.assertEqual(data["vcs"], "git")
        self.assertIn("git", data["vcs_detected"])
        self.assertNotIn("svn", data["vcs_detected"])
        self.assertTrue(data["vcs_available"])

    # ── /api/vcs/select ──────────────────────────────────────────────────

    def test_select_persists(self):
        """Selecting a VCS persists to config."""
        os.makedirs(os.path.join(self.tmpdir, ".svn"), exist_ok=True)
        with self._cfg_patch(), \
             patch.object(svn_helper, "is_available", return_value=True):
            r = self.client.post("/api/vcs/select",
                                json={"vcs": "git"})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["vcs"], "git")
            # Verify config was saved
            with open(self.config_path) as f:
                saved = json.load(f)
            self.assertEqual(saved["workspaces"][0].get("vcs"), "git")

    def test_select_unknown_vcs_400(self):
        """Selecting a VCS not detected returns 400."""
        with self._cfg_patch(), \
             patch.object(svn_helper, "is_available", return_value=False):
            r = self.client.post("/api/vcs/select",
                                json={"vcs": "svn"})
            self.assertEqual(r.status_code, 400)

    # ── /api/vcs/modified uses active VCS ────────────────────────────────

    def test_vcs_modified_uses_git(self):
        """When git is active, /api/vcs/modified returns git-tracked changes."""
        with open(os.path.join(self.tmpdir, "items.xml"), "w") as f:
            f.write("<changed/>")
        with self._cfg_patch(), \
             patch.object(svn_helper, "is_available", return_value=False):
            r = self.client.get("/api/vcs/modified")
        data = r.get_json()
        self.assertEqual(r.status_code, 200)
        names = [f["name"] for f in data["files"]]
        self.assertIn("items.xml", names)

    # ── Old /api/svn/* routes still work ─────────────────────────────────

    def test_old_svn_route_still_works(self):
        """Legacy /api/svn/modified route still returns data."""
        with open(os.path.join(self.tmpdir, "items.xml"), "w") as f:
            f.write("<changed/>")
        with self._cfg_patch(), \
             patch.object(svn_helper, "is_available", return_value=False):
            r = self.client.get("/api/svn/modified")
        self.assertEqual(r.status_code, 200)

    # ── SVN-only endpoints guarded ───────────────────────────────────────

    def test_merge_preview_requires_svn(self):
        """Merge preview returns vcs_unsupported when in git mode."""
        with self._cfg_patch(), \
             patch.object(svn_helper, "is_available", return_value=False):
            r = self.client.post("/api/merge/preview",
                                json={"file": "items.xml"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["error_code"], "vcs_unsupported")

    def test_svn_update_requires_svn(self):
        """SVN update returns vcs_unsupported when in git mode."""
        with self._cfg_patch(), \
             patch.object(svn_helper, "is_available", return_value=False):
            r = self.client.post("/api/svn/update",
                                json={"check_only": True})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["error_code"], "vcs_unsupported")

    def test_svn_remote_revision_requires_svn(self):
        """Remote revision check returns vcs_unsupported when in git mode."""
        with self._cfg_patch(), \
             patch.object(svn_helper, "is_available", return_value=False):
            r = self.client.get("/api/svn/remote-revision")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["error_code"], "vcs_unsupported")

    # ── /api/vcs/log returns labels ──────────────────────────────────────

    def test_vcs_log_has_labels(self):
        """Log entries include a 'label' field for display."""
        with self._cfg_patch(), \
             patch.object(svn_helper, "is_available", return_value=False):
            r = self.client.get(f"/api/vcs/log?file=items.xml")
        data = r.get_json()
        self.assertEqual(r.status_code, 200)
        for entry in data["entries"]:
            self.assertIn("label", entry)
            self.assertTrue(len(entry["label"]) >= 4)

    # ── diff/local works in git mode ─────────────────────────────────────

    def test_diff_local_git(self):
        """diff/local uses git for BASE content when in git mode."""
        with open(os.path.join(self.tmpdir, "items.xml"), "a") as f:
            f.write("<!-- changed -->")
        with self._cfg_patch(), \
             patch.object(svn_helper, "is_available", return_value=False):
            r = self.client.post("/api/diff/local",
                                json={"file": "items.xml"})
        data = r.get_json()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(data["old_label"], "Git HEAD")


if __name__ == "__main__":
    unittest.main(verbosity=2)
