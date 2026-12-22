#!/usr/bin/env python3
"""Optional, pinned private portfolio rendering; no private identity in public code."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PRIVATE_DIR = ROOT / "private-build"
INTERNAL_FILE = ROOT / "internal-build" / "completion-status.json"
PUBLIC_DIR = ROOT / "public"
ROUTE = "atlas.html"
NAV_LINK = "<a href='atlas.html'>Portfolio</a>"
PRIVATE_NAV = ("index.html", "projects.html", "completion.html", "exceptions.html", "operations.html")
MAX_RENDERER_BYTES = 128 * 1024


class PortfolioError(RuntimeError):
    """Safe, non-identifying integration error."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def parse_spec(spec_text, data):
    try:
        spec = json.loads(spec_text)
        if set(spec) != {"repository", "ref", "sha256", "path"}:
            raise ValueError
        repository = spec["repository"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", repository):
            raise ValueError
        if not re.fullmatch(r"[0-9a-f]{40}", spec["ref"]) or not re.fullmatch(r"[0-9a-f]{64}", spec["sha256"]):
            raise ValueError
        if not re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.py", spec["path"]):
            raise ValueError
        if data.get("schema_version") != 1 or data.get("view") != "internal-owner-completion":
            raise ValueError
        matching = [r for r in data["repositories"] if r.get("full_name") == repository]
        if len(matching) != 1 or matching[0].get("private") is not True or repository.split("/")[0] != data.get("owner"):
            raise ValueError
        return spec
    except (KeyError, ValueError, AttributeError, TypeError):
        raise PortfolioError("Private renderer configuration or owner dataset is invalid") from None


def fetch_pinned_source(spec, token):
    if not token:
        raise PortfolioError("Existing private read token unavailable")
    path = urllib.parse.quote(spec["path"], safe="/")
    url = "https://api.github.com/repos/" + spec["repository"] + "/contents/" + path + "?" + urllib.parse.urlencode({"ref": spec["ref"]})
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "Authorization": "Bearer " + token, "User-Agent": "owner-portfolio-renderer"})
    try:
        opener = urllib.request.build_opener(NoRedirect)
        with opener.open(request, timeout=20) as response:
            document = json.loads(response.read(MAX_RENDERER_BYTES * 2))
        if document.get("type") != "file" or document.get("encoding") != "base64":
            raise ValueError
        source = base64.b64decode(document["content"].replace("\n", ""), validate=True)
    except Exception:
        raise PortfolioError("Pinned private renderer could not be retrieved using existing read access") from None
    if not source or len(source) > MAX_RENDERER_BYTES or not hmac.compare_digest(hashlib.sha256(source).hexdigest(), spec["sha256"]):
        raise PortfolioError("Private renderer source digest mismatch")
    return source


def verify_output(path, data):
    # The reviewed renderer embeds the reduced owner dataset exactly once.
    content = path.read_text(encoding="utf-8")
    m = re.search(r"^const snapshot=(.+);$", content, re.MULTILINE)
    if not m:
        raise PortfolioError("Private output has no embedded dataset")
    try:
        embedded = json.loads(m.group(1))
        expected = {r["full_name"]: r for r in data["repositories"]}
        actual = {r["full_name"]: r for r in embedded["repositories"]}
        if len(actual) != len(embedded["repositories"]) or set(expected) != set(actual):
            raise ValueError
        if embedded.get("schema_version") != 1 or embedded.get("view") != "internal-owner-completion" or embedded.get("generated_at") != data.get("generated_at") or embedded.get("scan_state") != data.get("scan_state"):
            raise ValueError
        for key, record in expected.items():
            got = actual[key]
            if got.get("private") is not record.get("private") or got.get("url") != record.get("url"):
                raise ValueError
            declared = record["completion"]
            observed = got["completion"]
            for field in ("state", "overall_enabled", "overall_percentage"):
                if observed.get(field) != declared.get(field):
                    raise ValueError
            stages = [{k: s[k] for k in ("label", "completed", "total", "percentage")} for s in declared.get("stages", [])] if declared["state"] == "valid" else []
            if observed.get("stages") != stages:
                raise ValueError
    except (KeyError, TypeError, ValueError):
        raise PortfolioError("Private output differs from the trusted owner dataset") from None


def build(spec_text, token):
    if (PUBLIC_DIR / ROUTE).exists():
        raise PortfolioError("Private portfolio route found in public output")
    if not spec_text:
        # No route if disabled; a stale owner build must not be redeployed.
        (PRIVATE_DIR / ROUTE).unlink(missing_ok=True)
        return False
    try:
        data = json.loads(INTERNAL_FILE.read_text(encoding="utf-8"))
        spec = parse_spec(spec_text, data)
        source = fetch_pinned_source(spec, token)
        with tempfile.TemporaryDirectory(prefix="owner-portfolio-") as directory:
            tmp = Path(directory)
            renderer, out = tmp / "renderer.py", tmp / ROUTE
            renderer.write_bytes(source)
            # Source is exact-digest pinned. Do not pass tokens or deployment credentials.
            subprocess.run([sys.executable, "-I", str(renderer), str(INTERNAL_FILE), str(out)], env={"PATH": os.defpath, "HOME": directory}, cwd=directory, capture_output=True, timeout=30, check=True)
            verify_output(out, data)
            (PRIVATE_DIR / ROUTE).write_bytes(out.read_bytes())
        for filename in PRIVATE_NAV:
            path = PRIVATE_DIR / filename
            text = path.read_text(encoding="utf-8")
            if text.count("</nav>") != 1:
                raise PortfolioError("Private navigation structure changed")
            path.write_text(text.replace("</nav>", NAV_LINK + "</nav>", 1), encoding="utf-8")
        return True
    except PortfolioError:
        raise
    except Exception:
        raise PortfolioError("Private portfolio rendering or validation failed") from None


def main():
    try:
        enabled = build(os.getenv("OWNER_PORTFOLIO_RENDERER_SPEC", ""), os.getenv("PROJECT_STATUS_TOKEN", ""))
    except PortfolioError as exc:
        print(f"Private portfolio: {exc}", file=sys.stderr)
        return 1
    print("Private portfolio generated and matched to trusted dataset" if enabled else "Private portfolio not configured")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
