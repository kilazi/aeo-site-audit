#!/usr/bin/env python3
"""Smoke test: serves a made-up site and a fake Google API on localhost, runs every command.
Usage: python3 test/smoke.py"""
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)
        if detail:
            print(detail[-2000:])


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def serve_site():
    tmp = tempfile.mkdtemp(prefix="aeo-site-")
    shutil.copytree(os.path.join(HERE, "site"), os.path.join(tmp, "site"))
    root_dir = os.path.join(tmp, "site")
    srv = http.server.ThreadingHTTPServer(("localhost", 0), lambda *a, **k: Quiet(*a, directory=root_dir, **k))
    root = "http://localhost:%d" % srv.server_port
    for dp, _, files in os.walk(root_dir):
        for f in files:
            if f.endswith((".html", ".xml", ".txt")):
                p = os.path.join(dp, f)
                text = open(p).read().replace("__ROOT__", root)
                open(p, "w").write(text)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return root, tmp


class FakeGoogle(http.server.BaseHTTPRequestHandler):
    seen = []

    def _send(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        if self.path == "/token":
            extra = {"refresh_token": "fake-refresh"} if "grant_type=authorization_code" in body else {}
            return self._send(dict({"access_token": "fake-access", "expires_in": 3600}, **extra))
        q = json.loads(body)
        FakeGoogle.seen.append(q)
        ok = q["inspectionUrl"].endswith("/sourdough-starter/")
        self._send({"inspectionResult": {"indexStatusResult": {
            "verdict": "PASS" if ok else "NEUTRAL",
            "coverageState": "Submitted and indexed" if ok else "Discovered - currently not indexed",
            "lastCrawlTime": "2020-01-01T00:00:00Z" if ok else ""}}})

    def do_GET(self):
        self._send({"siteEntry": [{"siteUrl": "sc-domain:other.test"}, {"siteUrl": "sc-domain:localhost"}]})

    def log_message(self, *a):
        pass


def run(args, env=None):
    e = dict(os.environ, PYTHONPATH=REPO)
    e.update(env or {})
    return subprocess.run([sys.executable, "-m", "aeo_site_audit"] + args, capture_output=True, text=True,
                          env=e, timeout=120)


def main():
    root, tmp = serve_site()

    p = run(["audit", root, "--json"])
    check("audit exits 1 when there are errors", p.returncode == 1, p.stderr)
    d = json.loads(p.stdout)
    pages = {r["url"][len(root):]: r for r in d["pages"]}
    check("sitemap read from robots.txt", d["site_info"]["sitemap"] == root + "/sitemap.xml" and len(pages) == 4)
    check("llms.txt missing is reported", "llms.txt missing" in d["site_warnings"])
    good = pages["/blog/sourdough-starter/"]
    check("good page has no findings", not good["errors"] and not good["warnings"], json.dumps(good, indent=1))
    check("good page JSON-LD types", {"BlogPosting", "FAQPage", "BreadcrumbList"} <= set(good["types"]))
    check("home page is clean", not pages["/"]["errors"], json.dumps(pages["/"], indent=1))
    bad = " | ".join(pages["/blog/proofing-times/"]["errors"] + pages["/blog/proofing-times/"]["warnings"])
    for frag in ("title length", "description length", "canonical points to", "2 <h1>",
                 "FAQPage question without answer", "og:image", "img without alt", "no <h2>"):
        check("bad page: " + frag, frag in bad, bad)
    check("bad page: external links not flagged without --nofollow", "nofollow" not in bad)
    check("404 page reported", pages["/blog/old-recipe/"]["errors"] == ["HTTP 404"])

    p = run(["audit", root, "--nofollow", "--require", "BlogPosting"])
    check("--nofollow flags external link", "external link without nofollow" in p.stdout, p.stdout)
    check("--require flags missing type", "JSON-LD lacks BlogPosting" in p.stdout, p.stdout)
    check("text report has summary line", "errors," in p.stdout and "FAQPage on 2 of 4" in p.stdout, p.stdout)

    lst = os.path.join(tmp, "urls.txt")
    open(lst, "w").write(root + "/blog/sourdough-starter/\n")
    p = run(["audit", root, "--urls", lst])
    check("--urls with one good page exits 0", p.returncode == 0, p.stdout + p.stderr)

    g = http.server.ThreadingHTTPServer(("localhost", 0), FakeGoogle)
    threading.Thread(target=g.serve_forever, daemon=True).start()
    gurl = "http://localhost:%d" % g.server_port
    tok = os.path.join(tmp, "cfg", "token.json")
    env = {"AEO_GOOGLE_TOKEN_URL": gurl + "/token", "AEO_GSC_API": gurl, "AEO_TOKEN": tok}

    p = run(["index", root], env)
    check("index without login explains the login step", p.returncode != 0 and "aeo-site-audit login" in p.stderr,
          p.stderr)
    secret = os.path.join(tmp, "client_secret.json")
    json.dump({"installed": {"client_id": "id", "client_secret": "secret"}}, open(secret, "w"))
    e = dict(os.environ, PYTHONPATH=REPO, **env)
    lp = subprocess.Popen([sys.executable, "-m", "aeo_site_audit", "login", "--client-secret", secret,
                           "--no-browser"], stderr=subprocess.PIPE, text=True, env=e)
    url = ""
    while "accounts.google.com" not in url:
        url = lp.stderr.readline()
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url.strip()).query)
    check("login asks only for the read-only scope", q["scope"] == ["https://www.googleapis.com/auth/webmasters.readonly"])
    urllib.request.urlopen(q["redirect_uri"][0] + "?code=abc&state=" + q["state"][0], timeout=10).read()
    lp.wait(30)
    saved = json.load(open(tok)) if os.path.exists(tok) else {}
    check("login saves the refresh token", lp.returncode == 0 and saved.get("refresh_token") == "fake-refresh")
    check("token file is private (600)", os.stat(tok).st_mode & 0o777 == 0o600)
    p = run(["index", root], env)
    check("index runs", p.returncode == 0, p.stdout + p.stderr)
    check("index picks the matching property", "(sc-domain:localhost)" in p.stdout, p.stdout)
    check("index reports 1 of 4 indexed", "1 of 4 pages indexed" in p.stdout, p.stdout)
    check("index sends only inspect requests", all(set(q) == {"inspectionUrl", "siteUrl"} for q in FakeGoogle.seen))

    shutil.rmtree(tmp, ignore_errors=True)
    print("\n%d failed" % len(fails) if fails else "\nall passed")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
