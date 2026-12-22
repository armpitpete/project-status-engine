import base64
import hashlib
import json
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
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
