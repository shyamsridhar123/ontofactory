"""Create the factory's GitHub App from a manifest, and save its id and private key outside every repository.

    python tools/github_app.py --owner OWNER [--name NAME] [--out DIR] [--port 8765]

It serves one page on 127.0.0.1. Open that page in the browser you use for GitHub. The page posts the App manifest
to GitHub, where you sign in and click Create GitHub App. GitHub then sends the browser back to this script with a
one-time code. The script trades the code for the App's id, slug and private key (POST /app-manifests/{code}/
conversions), writes app.json and the key to --out (default ~/.ontofactory/github-app), prints the install link and
exits. Install the App on the target repository only. The key never goes to stdout or into a repository, and the
client secret and webhook secret in GitHub's reply are not kept.

    python tools/github_app.py --ruleset OWNER/REPO [--out DIR]

puts the ruleset named ontofactory on the repository's default branch: a commit reaches it only with the App's
factory-ci check run, the check cell's verdict (lifecycle/runner.py), and no one bypasses the rule.

The App gets the permissions the runner's writes need and no more: checks, contents, issues, pull requests and commit
statuses to write, metadata to read. It has no workflows permission, so it cannot push a change to .github/workflows.
"""

from __future__ import annotations

import argparse
import html
import json
import secrets
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PERMISSIONS = {"checks": "write", "contents": "write", "issues": "write", "pull_requests": "write",
               "statuses": "write", "metadata": "read"}
RULESET = "ontofactory"


def manifest(owner: str, name: str, redirect: str) -> dict:
    return {"name": name, "url": f"https://github.com/{owner}/ontofactory", "redirect_url": redirect,
            "description": "The ontofactory dark factory: posts its check runs and makes its GitHub writes.",
            "hook_attributes": {"url": "https://example.com/", "active": False}, "public": False,
            "default_permissions": PERMISSIONS, "default_events": []}


def convert(code: str) -> dict:
    req = urllib.request.Request(f"https://api.github.com/app-manifests/{urllib.parse.quote(code)}/conversions",
                                 method="POST", headers={"Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())


def save(app: dict, out: Path) -> Path:
    """Write the key and app.json; refuse to replace an App saved earlier."""
    out.mkdir(parents=True, exist_ok=True)
    meta = out / "app.json"
    if meta.exists():
        raise SystemExit(f"github_app: {meta} exists; move it away first")
    key = out / f"{app['slug']}.private-key.pem"
    key.write_text(app["pem"], encoding="ascii")
    meta.write_text(json.dumps({"app_id": app["id"], "slug": app["slug"], "key": str(key)}, indent=1) + "\n",
                    encoding="utf-8")
    return meta


def ruleset(app_id: int) -> dict:
    """The default branch takes only commits that carry the App's factory-ci check run, and no one bypasses it."""
    return {"name": RULESET, "target": "branch", "enforcement": "active", "bypass_actors": [],
            "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
            "rules": [{"type": "required_status_checks", "parameters": {
                "strict_required_status_checks_policy": False,
                "required_status_checks": [{"context": "factory-ci", "integration_id": app_id}]}}]}


def put_ruleset(repo: str, out: Path) -> int:
    """Create the ruleset, or replace the one of that name, with the operator's gh sign-in. GitHub takes an App as a
    check's source only once the App is installed and has posted a check run (tools/spoof_check.py posts one)."""
    app_id = json.loads((out / "app.json").read_text(encoding="utf-8"))["app_id"]
    gh = shutil.which("gh") or "gh"
    listed = json.loads(subprocess.run([gh, "api", f"repos/{repo}/rulesets"], capture_output=True, check=True,
                                       encoding="utf-8").stdout)
    found = [r["id"] for r in listed if r["name"] == RULESET]
    method, path = ("PUT", f"repos/{repo}/rulesets/{found[0]}") if found else ("POST", f"repos/{repo}/rulesets")
    proc = subprocess.run([gh, "api", "--method", method, path, "--input", "-"], input=json.dumps(ruleset(app_id)),
                          capture_output=True, encoding="utf-8")
    if proc.returncode:
        raise SystemExit(f"github_app: {method} {path} failed: {proc.stderr.strip()[-400:]}")
    print(f"github_app: ruleset {RULESET} ({json.loads(proc.stdout)['id']}) on {repo}'s default branch requires "
          f"factory-ci from App {app_id}, with no bypass")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--owner", help="the GitHub user that owns the App and the repositories")
    p.add_argument("--name", default="ontofactory-dark-factory", help="the App's name on GitHub")
    p.add_argument("--out", type=Path, default=Path.home() / ".ontofactory" / "github-app")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--ruleset", metavar="OWNER/REPO", help="instead of creating the App: put the ruleset that requires "
                   "the App's factory-ci check run on the repository's default branch")
    args = p.parse_args(argv)
    if args.ruleset:
        return put_ruleset(args.ruleset, args.out)
    if not args.owner:
        p.error("--owner is needed to create the App")
    state, done = secrets.token_urlsafe(16), []
    body = manifest(args.owner, args.name, f"http://127.0.0.1:{args.port}/done")
    form = (f'<form id="f" method="post" action="https://github.com/settings/apps/new?state={state}">'
            f'<input type="hidden" name="manifest" value="{html.escape(json.dumps(body), quote=True)}">'
            '<button>Create the GitHub App on GitHub</button></form>'
            '<script>document.getElementById("f").submit()</script>')

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            query = dict(urllib.parse.parse_qsl(url.query))
            if url.path == "/":
                page = form
            elif url.path == "/done" and query.get("state") == state and query.get("code"):
                meta = save(convert(query["code"]), args.out)
                slug = json.loads(meta.read_text(encoding="utf-8"))["slug"]
                link = f"https://github.com/apps/{slug}/installations/new"
                print(f"github_app: saved {slug} to {meta}; install it on the target repository only: {link}",
                      flush=True)
                page = f'Saved. Now install the App on the target repository only: <a href="{link}">{link}</a>'
                done.append(slug)
            else:
                page = "Unknown request: open / to start."
            data = f"<!doctype html><meta charset=utf-8><title>ontofactory App</title>{page}".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", args.port), Handler)
    print(f"github_app: open http://127.0.0.1:{args.port}/ in the browser you use for GitHub", flush=True)
    while not done:
        server.handle_request()
    return 0


if __name__ == "__main__":
    sys.exit(main())
