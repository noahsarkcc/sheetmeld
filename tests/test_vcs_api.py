"""
VCS dispatch API tests — Flask test client with real temporary git repo.
SVN detection is stubbed; git uses a real temp repo.
Run: python tests/test_vcs_api.py
"""
import os
import sys
import json
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server
import svn_helper
import git_helper
import xml_fingerprint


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


_ITEMS_XML = ('<?xml version="1.0"?>\n'
              '<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"'
              ' xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">'
              '<Worksheet ss:Name="Items"><Table>'
              '<Row><Cell><Data ss:Type="String">ID</Data></Cell>'
              '<Cell><Data ss:Type="String">Name</Data></Cell></Row>'
              '<Row><Cell><Data ss:Type="String">1</Data></Cell>'
              '<Cell><Data ss:Type="String">Apple</Data></Cell></Row>'
              '</Table></Worksheet></Workbook>')

_SS_NS = ('xmlns="urn:schemas-microsoft-com:office:spreadsheet" '
          'xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet"')


def _cell(text, kind="String", formula=None, style=None, comment=None):
    attrs = ""
    if style:
        attrs += ' ss:StyleID="%s"' % style
    if formula is not None:
        attrs += ' ss:Formula="%s"' % formula
    inner = '<Data ss:Type="%s">%s</Data>' % (kind, text)
    if comment:
        inner += '<Comment><ss:Data>%s</ss:Data></Comment>' % comment
    return "<Cell%s>%s</Cell>" % (attrs, inner)


def _sheet(name, *rows):
    body = "".join("<Row>%s</Row>" % "".join(cells) for cells in rows)
    return '<Worksheet ss:Name="%s"><Table>%s</Table></Worksheet>' % (name, body)


def _book(*sheets, styles=""):
    return ('<?xml version="1.0"?>\n<Workbook %s>%s%s</Workbook>'
            % (_SS_NS, styles, "".join(sheets)))


def _items_sheet(id_cell=None, name_cell=None):
    return _sheet("Items",
                  [_cell("ID"), _cell("Name")],
                  [id_cell or _cell("1", "Number"), name_cell or _cell("Apple")])


_SKILLS_SHEET = _sheet("Skills", [_cell("Skill")], [_cell("Fire")])
_BASE_BOOK = _book(_items_sheet(), _SKILLS_SHEET)
_STYLES = ('<Styles><Style ss:ID="s1"><Font ss:Bold="1"/>'
           '<Interior ss:Color="#FFFF00" ss:Pattern="Solid"/></Style></Styles>')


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
            f.write(_ITEMS_XML)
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
        _rmtree(self.tmpdir)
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

    # ── Workspace is a subdirectory of the git repository ────────────────
    # `git status` paths are relative to the repo root; the API must still
    # report names relative to the workspace (they are matched against
    # /api/files) and resolve the files on disk.

    def _use_subdir_workspace(self):
        """Commit config/xml/items.xml and point the workspace at that folder."""
        sub = os.path.join(self.tmpdir, "config", "xml")
        os.makedirs(sub)
        with open(os.path.join(sub, "items.xml"), "w", encoding="utf-8") as f:
            f.write(_ITEMS_XML)
        _run_git("add", "config", cwd=self.tmpdir)
        _run_git("commit", "-m", "subdir", cwd=self.tmpdir)
        self.config_data["workspaces"] = [{"name": "sub", "path": sub}]
        with open(self.config_path, "w") as f:
            json.dump(self.config_data, f)
        return sub

    def test_subdir_workspace_modified_diff_classify(self):
        sub = self._use_subdir_workspace()
        with open(os.path.join(sub, "items.xml"), "a") as f:
            f.write("<!-- changed -->")
        # a change elsewhere in the repo must not show up in this workspace
        with open(os.path.join(self.tmpdir, "items.xml"), "a") as f:
            f.write("<!-- outside -->")
        with self._cfg_patch(), \
             patch.object(svn_helper, "is_available", return_value=False):
            r = self.client.get("/api/vcs/modified")
            self.assertEqual(r.status_code, 200)
            files = r.get_json()["files"]
            self.assertEqual([f["name"] for f in files], ["items.xml"])
            self.assertTrue(os.path.isfile(files[0]["path"]), files[0]["path"])

            r = self.client.post("/api/diff/local", json={"file": "items.xml"})
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
            self.assertEqual(r.get_json()["old_label"], "Git HEAD")

            r = self.client.get("/api/vcs/modified-classify")
            self.assertEqual(list(r.get_json()["classify"]), ["items.xml"])

    # ── config.json handling ─────────────────────────────────────────────

    def test_config_hand_edit_is_picked_up(self):
        """README documents editing config.json by hand: no restart needed."""
        with self._cfg_patch():
            self.assertEqual(len(server._load_config()["workspaces"]), 1)
            self.config_data["workspaces"].append(
                {"name": "extra", "path": self.tmpdir})
            with open(self.config_path, "w") as f:
                json.dump(self.config_data, f)
            self.assertEqual(len(server._load_config()["workspaces"]), 2)

    def test_select_rejects_bad_body(self):
        """A malformed request is a 400, not an unhandled exception."""
        with self._cfg_patch(), \
             patch.object(svn_helper, "is_available", return_value=False):
            for payload in ({}, {"vcs": None}, {"vcs": ""}, ["git"]):
                r = self.client.post("/api/vcs/select", json=payload)
                self.assertEqual(r.status_code, 400, payload)
            r = self.client.post("/api/vcs/select", data="not json",
                                 content_type="application/json")
            self.assertEqual(r.status_code, 400)


class TestDataFingerprintHelpers(unittest.TestCase):
    """The pure helpers behind the data/meta verdict (no VCS needed)."""

    GOOD = _BASE_BOOK.encode("utf-8")

    def test_fingerprint_is_the_shared_function_or_none(self):
        self.assertEqual(server._data_fingerprint(self.GOOD, "a.xml"),
                         xml_fingerprint.fingerprint_xml(self.GOOD))
        nothing = [
            (None, "a.xml"),                    # content missing
            (self.GOOD, "a.xlsx"),              # binary Excel never has one
            (self.GOOD, "A.XLS"),
            (b"<notes><n>1</n></notes>", "a.xml"),   # not SpreadsheetML
            (b"<Workbook", "a.xml"),            # malformed
            (_BASE_BOOK, "a.xml"),              # str: no encoding guessing
        ]
        for content, name in nothing:
            with self.subTest(name=name, content=str(content)[:14]):
                self.assertIsNone(server._data_fingerprint(content, name))

    def test_change_needs_a_fingerprint_on_both_sides(self):
        other = _book(_items_sheet(name_cell=_cell("Pear")), _SKILLS_SHEET).encode()
        change = server._data_change(self.GOOD, other, "a.xml")
        self.assertEqual(change["version"], "sheet-data-v1")
        self.assertTrue(change["changed"])
        self.assertEqual(change["old"], xml_fingerprint.fingerprint_xml(self.GOOD))
        self.assertEqual(change["new"], xml_fingerprint.fingerprint_xml(other))
        self.assertFalse(server._data_change(self.GOOD, self.GOOD, "a.xml")["changed"])
        self.assertIsNone(server._data_change(self.GOOD, None, "a.xml"))
        self.assertIsNone(server._data_change(self.GOOD, other, "a.xlsx"))

    def test_attach_prefers_the_fingerprint_and_falls_back_to_the_cell_diff(self):
        def blank_summary(**counts):
            return {"summary": dict({"total_modified_cells": 0, "total_added_rows": 0,
                                     "total_removed_rows": 0}, **counts)}

        # a fingerprint change wins over an empty cell diff
        other = _book(_items_sheet(name_cell=_cell("Apple ")), _SKILLS_SHEET).encode()
        diff = blank_summary()
        self.assertTrue(server._attach_data_change(diff, self.GOOD, other, "a.xml"))
        self.assertTrue(diff["summary"]["data_changed"])
        self.assertEqual(set(diff["data_fingerprint"]), {"version", "old", "new"})
        # equal fingerprints win over a (hypothetical) cell diff: same data
        diff = blank_summary(total_modified_cells=3)
        self.assertFalse(server._attach_data_change(diff, self.GOOD, self.GOOD, "a.xml"))
        # no fingerprint: the cell diff decides, and no fingerprint is reported
        diff = blank_summary(total_added_rows=2)
        self.assertTrue(server._attach_data_change(diff, self.GOOD, self.GOOD, "a.xlsx"))
        self.assertNotIn("data_fingerprint", diff)
        diff = blank_summary()
        self.assertFalse(server._attach_data_change(diff, self.GOOD, self.GOOD, "a.xlsx"))

    def test_summary_verdict_reads_data_changed_before_the_row_counts(self):
        self.assertFalse(server._summary_has_data({"data_changed": False, "total_added_rows": 5}))
        self.assertTrue(server._summary_has_data({"data_changed": True}))
        # added / deleted files carry no fingerprint verdict: rows decide
        self.assertTrue(server._summary_has_data({"has_changes": True, "total_added_rows": 5}))
        self.assertFalse(server._summary_has_data({"has_changes": True, "total_removed_rows": 0}))
        self.assertFalse(server._summary_has_data({}))


@unittest.skipUnless(_git_available(), "git not installed")
class TestDataFingerprintApi(unittest.TestCase):
    """The data fingerprint decides what counts as a data change.

    Font, fill, comment and encoding edits keep it (gray dot, "metadata only");
    value, whitespace, cell type, formula, empty-sheet and sheet-order edits
    move it, although the stripped, text-only cell diff shows nothing for the
    last four.
    """

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="xmldev_fp_api_")
        _run_git("init", cwd=self.tmpdir)
        _run_git("config", "user.name", "Test", cwd=self.tmpdir)
        _run_git("config", "user.email", "test@local", cwd=self.tmpdir)
        self.path = os.path.join(self.tmpdir, "items.xml")
        self.base = self.commit(_BASE_BOOK, "base")
        self.config_path = os.path.join(self.tmpdir, "config.json")
        with open(self.config_path, "w") as f:
            json.dump({"workspaces": [{"name": "test", "path": self.tmpdir}],
                       "active_workspace": 0, "header_row": 1}, f)
        self.client = server.app.test_client()
        server._vcs_detect_cache.clear()

    def tearDown(self):
        _rmtree(self.tmpdir)
        server._vcs_detect_cache.clear()

    # ── helpers ──────────────────────────────────────────────────────────

    def write(self, content, name="items.xml"):
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        with open(os.path.join(self.tmpdir, name), "wb") as f:
            f.write(data)

    def commit(self, content, message, name="items.xml"):
        self.write(content, name)
        _run_git("add", name, cwd=self.tmpdir)
        _run_git("commit", "-m", message, cwd=self.tmpdir)
        return _run_git("rev-parse", "HEAD", cwd=self.tmpdir)

    def api(self, method, url, **kwargs):
        with TestVcsApi._ConfigPatch(self.config_path), \
             patch.object(svn_helper, "is_available", return_value=False):
            r = getattr(self.client, method)(url, **kwargs)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return r.get_json()

    def classify(self):
        return self.api("get", "/api/vcs/modified-classify")["classify"]

    def local_diff(self, name="items.xml"):
        return self.api("post", "/api/diff/local", json={"file": name})

    @staticmethod
    def restyled():
        return _book(_items_sheet(_cell("1", "Number", style="s1"),
                                  _cell("Apple", style="s1")),
                     _SKILLS_SHEET, styles=_STYLES)

    @staticmethod
    def renamed():
        return _book(_items_sheet(name_cell=_cell("Pear")), _SKILLS_SHEET)

    # ── same data: only the look changed ─────────────────────────────────

    def test_view_only_edits_keep_the_data_fingerprint(self):
        looks = {
            "font and fill": self.restyled(),
            "comment": _book(_items_sheet(name_cell=_cell("Apple", comment="why")),
                             _SKILLS_SHEET),
            "rich text tag": _book(_items_sheet(name_cell=_cell("App<B>le</B>")),
                                   _SKILLS_SHEET),
        }
        for label, xml in looks.items():
            with self.subTest(label):
                self.write(xml)
                self.assertEqual(self.classify(), {"items.xml": "meta"})
                diff = self.local_diff()
                self.assertFalse(diff["summary"]["has_changes"])
                self.assertFalse(diff["summary"]["data_changed"])
                fp = diff["data_fingerprint"]
                self.assertEqual(fp["version"], "sheet-data-v1")
                self.assertEqual(fp["old"], fp["new"])

    def test_utf16_resave_keeps_the_data_fingerprint(self):
        declared = _BASE_BOOK.replace('<?xml version="1.0"?>',
                                      '<?xml version="1.0" encoding="UTF-16"?>')
        self.write(declared.encode("utf-16"))
        self.assertEqual(self.classify(), {"items.xml": "meta"})
        fp = self.local_diff()["data_fingerprint"]
        self.assertEqual(fp["old"], fp["new"])

    # ── changed data ─────────────────────────────────────────────────────

    def test_value_change_is_a_data_change(self):
        self.write(self.renamed())
        self.assertEqual(self.classify(), {"items.xml": "data"})
        diff = self.local_diff()
        self.assertTrue(diff["summary"]["has_changes"])
        self.assertTrue(diff["summary"]["data_changed"])
        self.assertNotEqual(diff["data_fingerprint"]["old"], diff["data_fingerprint"]["new"])

    def test_changes_the_cell_diff_cannot_see_still_count_as_data(self):
        cases = {
            "trailing space": _book(_items_sheet(name_cell=_cell("Apple ")), _SKILLS_SHEET),
            "number to string": _book(_items_sheet(id_cell=_cell("1", "String")),
                                      _SKILLS_SHEET),
            "formula added": _book(_items_sheet(id_cell=_cell("1", "Number", formula="=1")),
                                   _SKILLS_SHEET),
            "sheet order": _book(_SKILLS_SHEET, _items_sheet()),
        }
        for label, xml in cases.items():
            with self.subTest(label):
                self.write(xml)
                self.assertEqual(self.classify(), {"items.xml": "data"})
                summary = self.local_diff()["summary"]
                # the parsed, stripped cell diff has nothing to show ...
                self.assertFalse(summary["has_changes"])
                # ... yet the data changed, and the response says so
                self.assertTrue(summary["data_changed"])

    def test_empty_sheet_is_part_of_the_data(self):
        self.write(_book(_items_sheet(), _SKILLS_SHEET, _sheet("Empty")))
        self.assertEqual(self.classify(), {"items.xml": "data"})
        summary = self.local_diff()["summary"]
        self.assertTrue(summary["data_changed"])
        self.assertEqual(summary["total_added_rows"], 0)

    # ── two revisions and the version overview ───────────────────────────

    def test_revision_endpoints_report_the_verdict(self):
        looks = self.commit(self.restyled(), "restyle")
        data = self.commit(self.renamed(), "rename item")

        def revisions(rev_old, rev_new):
            return self.api("post", "/api/diff/revisions", json={
                "file": "items.xml", "rev_old": rev_old, "rev_new": rev_new})

        style_only = revisions(self.base, looks)
        self.assertFalse(style_only["summary"]["has_changes"])
        self.assertFalse(style_only["summary"]["data_changed"])
        self.assertEqual(style_only["data_fingerprint"]["old"],
                         style_only["data_fingerprint"]["new"])

        renamed = revisions(looks, data)
        self.assertTrue(renamed["summary"]["data_changed"])
        self.assertNotEqual(renamed["data_fingerprint"]["old"],
                            renamed["data_fingerprint"]["new"])

        # the working copy is read as raw bytes too
        self.write(self.renamed().replace("Pear", "Pear "))
        working = revisions(data, "WORKING")
        self.assertFalse(working["summary"]["has_changes"])
        self.assertTrue(working["summary"]["data_changed"])

    def test_overview_counts_files_by_fingerprint(self):
        looks = self.commit(self.restyled(), "restyle")
        data = self.commit(self.renamed(), "rename item")
        retyped = self.commit(
            _book(_items_sheet(id_cell=_cell("1", "String"), name_cell=_cell("Pear")),
                  _SKILLS_SHEET), "id becomes text")

        def overview(rev_old, rev_new):
            return self.api("post", "/api/diff/overview",
                            json={"rev_old": rev_old, "rev_new": rev_new})

        meta = overview(self.base, looks)
        self.assertEqual(meta["total_files"], 1)
        self.assertEqual(meta["data_changed_files"], 0)
        summary = meta["files"][0]["summary"]
        self.assertFalse(summary["has_changes"])
        self.assertFalse(summary["data_changed"])

        changed = overview(self.base, data)
        self.assertEqual(changed["data_changed_files"], 1)
        self.assertTrue(changed["files"][0]["summary"]["data_changed"])

        # only the cell type changed: the cell diff is empty, the data is not
        invisible = overview(data, retyped)
        self.assertEqual(invisible["data_changed_files"], 1)
        summary = invisible["files"][0]["summary"]
        self.assertFalse(summary["has_changes"])
        self.assertTrue(summary["data_changed"])

    # ── no fingerprint: the cell diff keeps deciding ─────────────────────

    def test_non_spreadsheetml_xml_falls_back_to_the_cell_diff(self):
        self.commit("<notes><n>1</n></notes>", "notes", name="notes.xml")
        self.write("<notes><n>2</n></notes>", name="notes.xml")
        self.assertEqual(self.classify(), {"notes.xml": "meta"})
        diff = self.local_diff("notes.xml")
        self.assertFalse(diff["summary"]["data_changed"])
        self.assertNotIn("data_fingerprint", diff)

    def test_unreadable_working_copy_is_still_classified_as_data(self):
        self.write(_BASE_BOOK[:-30])  # truncated: not well-formed XML
        self.assertEqual(self.classify(), {"items.xml": "data"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
