import base64
import hashlib
import json
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import render_owner_portfolio as subject

SOURCE = b'print("synthetic fixture only")\n'
def dataset():
    return {"schema_version": 1, "view": "internal-owner-completion", "owner": "owner",
            "generated_at": "2026-01-01T00:00:00Z", "scan_state": "complete",
            "repositories": [{"name":"fixture", "full_name":"owner/fixture", "private":True,
                              "url":"https://github.com/owner/fixture",
                              "completion":{"state":"valid", "overall_enabled":False,
                              "overall_percentage":None, "stages":[{"label":"Stage", "completed":1, "total":2, "percentage":50.0}]}}]}
def spec():
    return {"repository":"owner/fixture", "ref":"1"*40, "sha256":hashlib.sha256(SOURCE).hexdigest(), "path":"dashboard/renderer.py"}

class OwnerPortfolioTests(unittest.TestCase):
    def test_config_requires_private_repository_and_pinned_identity(self):
        d=dataset()
        self.assertEqual(subject.parse_spec(json.dumps(spec()),d),spec())
        d["repositories"][0]["private"]=False
        with self.assertRaises(subject.PortfolioError):
            subject.parse_spec(json.dumps(spec()),d)
        d=dataset()
        for field,value in [("ref","main"),("path","../renderer.py"),("repository","outside/fixture"),("sha256","x")]:
            s=spec();s[field]=value
            with self.assertRaises(subject.PortfolioError):
                subject.parse_spec(json.dumps(s),d)
        d["view"]="public"
        with self.assertRaises(subject.PortfolioError):
            subject.parse_spec(json.dumps(spec()),d)

    def test_existing_read_token_is_required_and_no_redirect(self):
        with self.assertRaises(subject.PortfolioError):
            subject.fetch_pinned_source(spec(),"")
        self.assertIsNone(subject.NoRedirect().redirect_request())

    def test_fetched_source_must_match_pin(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps({"type":"file","encoding":"base64","content":base64.b64encode(SOURCE).decode()}).encode()
        opener = MagicMock()
        opener.open.return_value = response
        with patch.object(subject.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(subject.fetch_pinned_source(spec(),"test-token"), SOURCE)
            config=spec();config["sha256"]="0"*64
            with self.assertRaisesRegex(subject.PortfolioError,"digest mismatch"):
                subject.fetch_pinned_source(config,"test-token")

    def test_output_validated_count_and_exact_stage_data(self):
        d=dataset()
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/"atlas.html"
            out.write_text("const snapshot="+json.dumps(d)+";\n")
            subject.verify_output(out,d)
            wrong=dataset();wrong["repositories"][0]["completion"]["stages"][0]["completed"]=2
            out.write_text("const snapshot="+json.dumps(wrong)+";\n")
            with self.assertRaises(subject.PortfolioError):subject.verify_output(out,d)

    def test_disabled_does_not_fetch_and_never_allows_public_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);public=root/"public";private=root/"private-build"
            public.mkdir();private.mkdir()
            with patch.object(subject,"PUBLIC_DIR",public), patch.object(subject,"PRIVATE_DIR",private), patch.object(subject,"fetch_pinned_source") as fetch:
                (private/"atlas.html").write_text("stale")
                self.assertFalse(subject.build("",""))
                self.assertFalse((private/"atlas.html").exists())
                fetch.assert_not_called()
                (public/"atlas.html").write_text("bad")
                with self.assertRaises(subject.PortfolioError):subject.build("","")

    def test_renderer_environment_preserves_only_trusted_runtime_lib(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "python"
            runtime_lib = base / "lib"
            runtime_lib.mkdir(parents=True)
            with patch.object(subject.sys, "base_prefix", str(base)), patch.dict(
                os.environ, {"LD_LIBRARY_PATH": "/untrusted:" + str(runtime_lib), "PROJECT_STATUS_TOKEN": "secret", "PYTHONPATH": "/untrusted"}, clear=True
            ):
                self.assertEqual(subject.renderer_environment(tmp), {"PATH": os.defpath, "HOME": tmp, "LD_LIBRARY_PATH": str(runtime_lib.resolve())})
            with patch.object(subject.sys, "base_prefix", str(base)), patch.dict(
                os.environ, {"LD_LIBRARY_PATH": "/untrusted", "PROJECT_STATUS_TOKEN": "secret"}, clear=True
            ):
                self.assertEqual(subject.renderer_environment(tmp), {"PATH": os.defpath, "HOME": tmp})

    def test_renderer_preflight_distinguishes_runtime_from_data_failure(self):
        with patch.object(subject.subprocess, "run", side_effect=subprocess.CalledProcessError(127, ["python"], stderr=b"private data")):
            with self.assertRaisesRegex(subject.PortfolioError, "Python startup failed .*127"):
                subject.run_private_renderer(Path("renderer.py"), Path("output.html"), "/tmp")

        with patch.object(subject.subprocess, "run", side_effect=[None, subprocess.CalledProcessError(1, ["python"], stderr=b"private data\nValueError: Invalid or duplicate repository identity\n")]):
            with self.assertRaisesRegex(subject.PortfolioError, "category: repository identity") as ctx:
                subject.run_private_renderer(Path("renderer.py"), Path("output.html"), "/tmp")
            self.assertNotIn("private data", str(ctx.exception))

        with patch.object(subject.subprocess, "run", side_effect=[None, subprocess.CalledProcessError(1, ["python"], stderr=b"unrecognised private details")]):
            with self.assertRaisesRegex(subject.PortfolioError, "category: unclassified") as ctx:
                subject.run_private_renderer(Path("renderer.py"), Path("output.html"), "/tmp")
            self.assertNotIn("unrecognised private details", str(ctx.exception))

    def test_link_targets_actual_owner_menu_not_project_filters(self):
        from test_dual_status import project, NOW
        import dual_status as dual
        source = dual.build_private_data([project("fixture", 1, private=True)], [], NOW)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(dual, "PRIVATE_OUT_DIR", root):
                dual.write_private_outputs(source)
            for filename in subject.PRIVATE_NAV:
                original = (root / filename).read_text(encoding="utf-8")
                linked = subject.add_owner_nav_link(original)
                self.assertEqual(linked.count(subject.NAV_LINK), 1)
                self.assertEqual(linked.replace(subject.NAV_LINK, "", 1), original)
                owner_menu = linked.split("aria-label='Owner dashboard'>", 1)[1].split("</nav>", 1)[0]
                self.assertIn(subject.NAV_LINK, owner_menu)
                if filename == "projects.html":
                    filters = linked.split("aria-label='Project filters'>", 1)[1].split("</nav>", 1)[0]
                    self.assertNotIn(subject.NAV_LINK, filters)
                    self.assertEqual(original.count("</nav>"), 2)

    def test_owner_navigation_fails_closed_when_missing_or_ambiguous(self):
        marker = "<nav class='site-nav' aria-label='Owner dashboard'>"
        for text in ("<nav>filters</nav>", marker + "no closing tag", marker + marker + "</nav></nav>",
                     marker + subject.NAV_LINK + "</nav>"):
            with self.subTest(text=text):
                with self.assertRaises(subject.PortfolioError):
                    subject.add_owner_nav_link(text)


    def test_priority_data_fetch_uses_existing_private_repo_and_no_redirect(self):
        value = {"schema_version":1, "updated":"2027-01-01", "priorities":[]}
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps({"type":"file","encoding":"base64",
            "content":base64.b64encode(json.dumps(value).encode()).decode()}).encode()
        opener = MagicMock()
        opener.open.return_value = response
        with patch.object(subject.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(subject.fetch_owner_priorities(spec(),"test-token"), value)
            request = opener.open.call_args.args[0]
            self.assertEqual(request.full_url, "https://api.github.com/repos/owner/fixture/contents/owner-priorities.json")
            opener.open.side_effect = urllib.error.HTTPError(request.full_url, 404, "not found", {}, None)
            self.assertIsNone(subject.fetch_owner_priorities(spec(),"test-token"))
            opener.open.side_effect = urllib.error.HTTPError(request.full_url, 403, "private details", {}, None)
            with self.assertRaisesRegex(subject.PortfolioError, "Owner priority data unavailable"):
                subject.fetch_owner_priorities(spec(),"test-token")

    def priority_fixture(self):
        return {"schema_version":1,"updated":"2027-01-01","priorities":[
            {"repository":"owner/fixture","title":"Chosen & <test>","done":"Verified <script>","next":"One small step"}]}

    def test_priority_order_escaping_and_safe_destination(self):
        d=dataset()
        d["repositories"].append(dict(d["repositories"][0],name="second",full_name="owner/second",url="https://github.com/owner/second"))
        value=self.priority_fixture()
        value["priorities"].insert(0,{"repository":"owner/second","title":"First selected","done":"Done","next":"Next"})
        section=subject.owner_priority_section(value,d)
        self.assertLess(section.index("First selected"),section.index("Chosen"))
        self.assertIn("atlas.html#second",section)
        self.assertIn("Chosen &amp; &lt;test&gt;",section)
        self.assertIn("Verified &lt;script&gt;",section)
        self.assertNotIn("<script>",section)
        self.assertIn("not ranked by activity",section)
        self.assertIn("href='#second'",subject.owner_priority_section(value,d,atlas=True))
        for bad in (dict(value,updated="tomorrow"),dict(value,priorities=value["priorities"]*3),
                    dict(value,priorities=[dict(value["priorities"][0],repository="other/secret")]),
                    dict(value,priorities=[value["priorities"][0]]*2),
                    dict(value,priorities=[dict(value["priorities"][0],title="<x>"*121)])):
            with self.assertRaises(subject.PortfolioError):
                subject.owner_priority_section(bad,d)

    def test_priority_insertion_leaves_existing_search_and_snapshot_and_labels_activity(self):
        section=subject.owner_priority_section(self.priority_fixture(),dataset())
        overview="<main id='content'><h2>Do Next</h2><p>Other information</p></main>"
        result=subject.add_owner_priorities(overview,section)
        self.assertIn("Recent repository activity",result)
        self.assertLess(result.index("Your chosen priorities"),result.index("Recent repository activity"))
        atlas='<div id="overview"><section class="energy-panel"></section><input id="q"><script>const snapshot=fixture;</script></div>'
        result=subject.add_owner_priorities(atlas,section,atlas=True)
        self.assertIn("id=\"q\"",result)
        self.assertIn("const snapshot=fixture;",result)
        self.assertIn("#overview .energy-panel",result)
        self.assertLess(result.index("Your chosen priorities"),result.index("energy-panel"))
        with self.assertRaises(subject.PortfolioError):
            subject.add_owner_priorities("unrelated",section)

    def test_priority_build_private_only_and_snapshot_unchanged(self):
        d=dataset()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            public=root/"public";private=root/"private-build"
            public.mkdir();private.mkdir()
            (public/"index.html").write_text("unchanged public")
            datafile=root/"completion.json";datafile.write_text(json.dumps(d))
            for filename in subject.PRIVATE_NAV:
                (private/filename).write_text("<nav class='site-nav' aria-label='Owner dashboard'></nav><main id='content'><h2>Do Next</h2></main>")
            def render_fixture(renderer,output,directory):
                output.write_text('<div id="overview"><section class="energy-panel"></section></div>\nconst snapshot='+json.dumps(d)+';\n')
            with patch.object(subject,"PUBLIC_DIR",public),patch.object(subject,"PRIVATE_DIR",private),patch.object(subject,"INTERNAL_FILE",datafile),patch.object(subject,"fetch_pinned_source",return_value=SOURCE),patch.object(subject,"fetch_owner_priorities",return_value=self.priority_fixture()),patch.object(subject,"run_private_renderer",side_effect=render_fixture):
                self.assertTrue(subject.build(json.dumps(spec()),"test-token"))
            self.assertEqual((public/"index.html").read_text(),"unchanged public")
            self.assertFalse((public/"atlas.html").exists())
            self.assertIn("Your chosen priorities",(private/"index.html").read_text())
            self.assertIn("Your chosen priorities",(private/"atlas.html").read_text())
            self.assertNotIn("Your chosen priorities",(private/"projects.html").read_text())
            subject.verify_output(private/"atlas.html",d)

    def test_workflow_preflight_and_postcheck_and_public_upload(self):
        workflow=(SCRIPTS.parent/".github/workflows/status.yml").read_text()
        pre=workflow.index("Check private portfolio route before deployment")
        deploy=workflow.index("Deploy private owner dashboard to pinned Oracle target")
        after=workflow.index("Verify anonymous access remains blocked")
        self.assertLess(pre,deploy);self.assertLess(deploy,after)
        self.assertEqual(workflow.count("https://command.vaelinya.uk/private/project-status-engine/atlas.html"),2)
        self.assertIn("path: public",workflow)
        self.assertNotIn("path: private-build",workflow)
        self.assertIn("OWNER_PORTFOLIO_RENDERER_SPEC: ${{ secrets.OWNER_PORTFOLIO_RENDERER_SPEC }}",workflow)

if __name__ == "__main__":
    unittest.main()
