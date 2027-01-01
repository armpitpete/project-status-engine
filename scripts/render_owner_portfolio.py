#!/usr/bin/env python3
"""Optional, pinned private portfolio rendering; no private identity in public code."""
from __future__ import annotations

import base64
import datetime
import html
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
import urllib.error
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



MAX_PRIORITY_BYTES = 16 * 1024
PRIORITY_PATH = "owner-priorities.json"


def fetch_owner_priorities(spec, token):
    """Read optional plain data from the same approved private repository.

    The executable renderer remains pinned. This file is data only, fetched
    with the existing read token and never copied into public output or logs.
    """
    url = "https://api.github.com/repos/" + spec["repository"] + "/contents/" + PRIORITY_PATH
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "Authorization": "Bearer " + token, "User-Agent": "owner-portfolio-renderer"})
    try:
        opener = urllib.request.build_opener(NoRedirect)
        with opener.open(request, timeout=20) as response:
            raw = response.read(MAX_PRIORITY_BYTES * 2 + 1)
        if len(raw) > MAX_PRIORITY_BYTES * 2:
            raise ValueError
        document = json.loads(raw)
        if document.get("type") != "file" or document.get("encoding") != "base64":
            raise ValueError
        content = base64.b64decode(document["content"].replace("\n", ""), validate=True)
        if len(content) > MAX_PRIORITY_BYTES:
            raise ValueError
        return json.loads(content)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise PortfolioError("Owner priority data unavailable") from None
    except Exception:
        raise PortfolioError("Owner priority data unavailable") from None


def owner_priority_section(value, data, atlas=False):
    """Render only validated, escaped owner data, never a score or instruction."""
    if not isinstance(value, dict) or set(value) != {"schema_version", "updated", "priorities"} or type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise PortfolioError("Owner priority data invalid")
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value["updated"]):
            raise ValueError
        datetime.date.fromisoformat(value["updated"])
        rows = value["priorities"]
        if not isinstance(rows, list) or not 1 <= len(rows) <= 5:
            raise ValueError
        repos = {r["full_name"]: r for r in data["repositories"]}
        seen = set()
        items = []
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"repository", "title", "done", "next"}:
                raise ValueError
            full = row["repository"]
            if full in seen or full not in repos or not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", full):
                raise ValueError
            seen.add(full)
            for field, limit in (("title", 120), ("done", 600), ("next", 600)):
                if not isinstance(row[field], str) or not row[field].strip() or len(row[field]) > limit:
                    raise ValueError
            name = full.split("/", 1)[1]
            href = ("" if atlas else "atlas.html") + "#" + name
            items.append("<li><strong><a href='" + html.escape(href, quote=True) + "'>" + html.escape(row["title"]) + "</a></strong><p><b>Done:</b> " + html.escape(row["done"]) + "</p><p><b>Next:</b> " + html.escape(row["next"]) + "</p></li>")
        note = " Repository scan is partial; check the project record before acting." if data.get("scan_state") == "partial" else ""
        return ("<section class='panel' id='owner-chosen-priorities'><h2>Your chosen priorities</h2><p>Decided by you · "
                + html.escape(value["updated"]) + " · not ranked by activity." + note
                + " These are orientation records, not permission to implement or publish.</p><ol>"
                + "".join(items) + "</ol></section>")
    except (TypeError, ValueError, KeyError, AttributeError):
        raise PortfolioError("Owner priority data invalid") from None


def add_owner_priorities(text, section, atlas=False, valid=True):
    """Insert into private pages only; do not alter the embedded data."""
    marker = '<section class="energy-panel"' if atlas else "<main id='content'>"
    if text.count(marker) != 1 or "id='owner-chosen-priorities'" in text:
        raise PortfolioError("Private priority insertion point changed")
    if atlas:
        # The pinned renderer contains dated example suggestions. When an
        # actual owner list is present, keep the full search and historical
        # wins, but do not present old suggestions as current priorities.
        if valid:
            section += "<style>#overview .energy-panel,#overview .today,#overview .queue{display:none}</style>"
        return text.replace(marker, section + marker, 1)
    return text.replace(marker, marker + section, 1).replace("<h2>Do Next</h2>", "<h2>Recent repository activity</h2>", 1)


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


def renderer_environment(directory):
    """Keep just the setup-python runtime library directory, not inherited credentials."""
    env = {"PATH": os.defpath, "HOME": directory}
    runtime_lib = (Path(sys.base_prefix) / "lib").resolve()
    # setup-python exports LD_LIBRARY_PATH on the owned Linux runner. Its Python
    # may need the corresponding shared lib even when started with -I.
    # Never pass arbitrary inherited library directories or any other env key.
    entries = os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep)
    if runtime_lib.is_dir() and any(
        Path(entry).is_absolute() and Path(entry).resolve() == runtime_lib
        for entry in entries if entry
    ):
        env["LD_LIBRARY_PATH"] = str(runtime_lib)
    return env


def run_private_renderer(renderer, output, directory):
    env = renderer_environment(directory)
    try:
        subprocess.run(
            [sys.executable, "-I", "-c", "import json; print('runtime-ready')"],
            env=env, cwd=directory, capture_output=True, timeout=10, check=True,
        )
    except subprocess.CalledProcessError as exc:
        raise PortfolioError(f"Isolated renderer Python startup failed (exit {exc.returncode})") from None
    except subprocess.TimeoutExpired:
        raise PortfolioError("Isolated renderer Python startup timed out") from None
    try:
        subprocess.run(
            [sys.executable, "-I", str(renderer), str(INTERNAL_FILE), str(output)],
            env=env, cwd=directory, capture_output=True, timeout=30, check=True,
        )
    except subprocess.TimeoutExpired:
        raise PortfolioError("Private renderer exceeded its time limit") from None
    except subprocess.CalledProcessError as exc:
        # Public Actions logs must not print child stderr, private paths or data.
        # Recognise only fixed, non-sensitive exception text from the pinned renderer.
        known = {
            "Expected owner-only completion dataset v1; public and redacted views are refused": "input schema/owner",
            "Repository count mismatch": "repository count",
            "Invalid or duplicate repository identity": "repository identity",
            "Invalid completion state": "completion state",
            "Valid progress has no stages": "missing stages",
            "Invalid stage count": "stage count",
            "Invalid overall count": "overall count",
            "Refusing a public output path": "output path",
        }
        stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        last = stderr.rstrip().splitlines()[-1:]
        category = next((label for reason, label in known.items() if last == ["ValueError: " + reason]), "unclassified")
        raise PortfolioError(f"Private renderer execution failed (exit {exc.returncode}; category: {category})") from None


def add_owner_nav_link(text):
    marker = "<nav class='site-nav' aria-label='Owner dashboard'>"
    if text.count(marker) != 1:
        raise PortfolioError("Private owner navigation missing or ambiguous")
    before, _, remainder = text.partition(marker)
    links, closing, after = remainder.partition("</nav>")
    if not closing or "<nav" in links or "href='atlas.html'" in links:
        raise PortfolioError("Private owner navigation structure changed")
    return before + marker + links + NAV_LINK + closing + after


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
        priority_value = None
        priority_error = False
        try:
            priority_value = fetch_owner_priorities(spec, token)
        except PortfolioError:
            priority_error = True
        priority_sections = None
        if priority_value is not None:
            try:
                priority_sections = (owner_priority_section(priority_value, data), owner_priority_section(priority_value, data, atlas=True))
            except PortfolioError:
                priority_error = True
        if priority_error:
            notice = "<section class='panel' id='owner-chosen-priorities'><h2>Your chosen priorities</h2><p>Priority record unavailable; recent repository activity is not the owner priority order.</p></section>"
            priority_sections = (notice, notice)
        with tempfile.TemporaryDirectory(prefix="owner-portfolio-") as directory:
            tmp = Path(directory)
            renderer, out = tmp / "renderer.py", tmp / ROUTE
            renderer.write_bytes(source)
            # Source is exact-digest pinned. Do not pass tokens or deployment credentials.
            run_private_renderer(renderer, out, directory)
            verify_output(out, data)
            if priority_sections:
                out.write_text(add_owner_priorities(out.read_text(encoding="utf-8"), priority_sections[1], atlas=True, valid=not priority_error), encoding="utf-8")
                verify_output(out, data)
            (PRIVATE_DIR / ROUTE).write_bytes(out.read_bytes())
        # Validate every owner navigation before writing any link. The Projects
        # page also contains a separate Project filters navigation.
        pages = {}
        for filename in PRIVATE_NAV:
            path = PRIVATE_DIR / filename
            text = add_owner_nav_link(path.read_text(encoding="utf-8"))
            if filename == "index.html" and priority_sections:
                text = add_owner_priorities(text, priority_sections[0])
            pages[path] = text
        for path, text in pages.items():
            path.write_text(text, encoding="utf-8")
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
