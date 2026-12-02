#!/usr/bin/env python3
"""Smoke test: serve a made-up site and a fake Search Console on localhost, run both commands.

    python3 test/run.py
"""
import http.server
import json
import os
import subprocess
import sys
import threading
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DESC = "A made-up page that exists only to test aeo-site-audit, long enough to pass the length check."


def good_page(base, path):
    ld = json.dumps({"@context": "https://schema.org", "@graph": [
        {"@type": "BlogPosting", "headline": "Good page"},
        {"@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": "Q?"}]},
        {"@type": "BreadcrumbList", "itemListElement": []}]})
    return f"""<!doctype html><html lang="en"><head><title>Good page</title>
<meta name="viewport" content="width=device-width"><meta name="description" content="{DESC}">
<link rel="canonical" href="{base}{path}">
<meta property="og:title" content="Good"><meta property="og:description" content="Good">
<meta property="og:image" content="{base}/og.png"><meta property="og:url" content="{base}{path}">
<meta name="twitter:card" content="summary_large_image">
<script type="application/ld+json">{ld}</script></head>
<body><h1>Good page</h1><h2>Why?</h2><img src="/a.png" alt="a">
<a href="https://other.example.org/" rel="nofollow">ref</a><a href="{base}/">home</a></body></html>"""


BAD_PAGE = """<!doctype html><html><head><title>%s</title><meta name="robots" content="noindex">
<script type="application/ld+json">{not json</script></head>
<body><h1>One</h1><h1>Two</h1><img src="/x.png"><a href="https://other.example.org/">x</a></body></html>""" % ("T" * 70)


class Site(http.server.BaseHTTPRequestHandler):
    def send(self, code, body, ctype="text/html"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body.encode())

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        p = self.path
        if p == "/sitemap.xml":
            self.send(200, f'<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                           f'<sitemap><loc>{base}/sitemap-posts.xml</loc></sitemap></sitemapindex>', "application/xml")
        elif p == "/sitemap-posts.xml":
            locs = "".join(f"<url><loc>{base}{x}</loc></url>" for x in ("/blog/good/", "/blog/bad/", "/blog/gone/"))
            self.send(200, f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{locs}</urlset>', "application/xml")
        elif p == "/robots.txt":
            self.send(200, f"User-agent: *\nSitemap: {base}/sitemap.xml\n", "text/plain")
        elif p == "/og.png":
            self.send(200, "png", "image/png")
        elif p == "/blog/good/":
            self.send(200, good_page(base, p))
        elif p == "/blog/bad/":
            self.send(200, BAD_PAGE)
        else:  # no llms.txt, /blog/gone/ is a 404
            self.send(404, "not found")

    def do_POST(self):  # fake Google token + URL Inspection endpoints
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n).decode()
        if self.path == "/token":
            tok = {"access_token": "fake-access"}
            if "grant_type=authorization_code" in body and "code_verifier=" in body:
                tok["refresh_token"] = "fake-refresh"
            self.send(200, json.dumps(tok), "application/json")
            return
        assert self.headers["Authorization"] == "Bearer fake-access"
        q = json.loads(body)
        ok = q["inspectionUrl"].endswith("/good/")
        r = {"verdict": "PASS" if ok else "NEUTRAL",
             "coverageState": "Submitted and indexed" if ok else "Discovered - currently not indexed"}
        self.send(200, json.dumps({"inspectionResult": {"indexStatusResult": r}}), "application/json")

    def log_message(self, *a):
        pass


def cli(*args, env=None):
    e = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "src"), **(env or {}))
    return subprocess.run([sys.executable, "-m", "aeo_site_audit", *args], capture_output=True, text=True, env=e)


def main():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    fails = []

    def check(name, cond):
        print(("ok   " if cond else "FAIL ") + name)
        cond or fails.append(name)

    r = cli("audit", base, "--json")
    rep = json.loads(r.stdout)
    pg = rep["pages"]
    checks_of = lambda u: {f["check"] for f in pg[base + u]}
    check("audit exits 1 when errors exist", r.returncode == 1)
    check("sitemap index followed (3 pages)", len(pg) == 3)
    check("good page has no findings", pg[base + "/blog/good/"] == [])
    bad = checks_of("/blog/bad/")
    for c in ("noindex", "title", "description", "canonical", "h1", "lang", "viewport", "og", "jsonld", "img-alt", "nofollow", "h2", "faq"):
        check(f"bad page flags {c}", c in bad)
    check("missing page flags http", checks_of("/blog/gone/") == {"http"})
    check("site flags missing llms.txt", [f["check"] for f in rep["site_findings"]] == ["llms"])

    r = cli("audit", base, "--page", base + "/blog/good/", "--skip", "llms")
    check("single clean page exits 0", r.returncode == 0 and "1 pages, 0 errors, 0 warnings" in r.stdout)
    r = cli("audit", base, "--match", "/bad/", "--skip", "nofollow,faq,h2,img-alt,llms", "--require-types", "Article")
    check("--match and --skip work", "nofollow" not in r.stdout and "1 pages" in r.stdout)

    env = {"AEO_TOKEN_ENDPOINT": base + "/token", "AEO_GSC_ENDPOINT": base + "/inspect"}
    tok = os.path.join(ROOT, "test", ".token-fixture.json")
    with open(tok, "w") as f:
        json.dump({"client_id": "id.apps.googleusercontent.com", "client_secret": "s", "refresh_token": "r"}, f)
    try:
        r = cli("index", base, "--token", tok, "--json", env=env)
        out = json.loads(r.stdout)
        check("index uses default property", out["property"] == "sc-domain:127.0.0.1")
        check("index reports 1 of 3 indexed", [u["indexed"] for u in out["urls"]] == [True, False, False])
        r = cli("index", base, "--token", tok, "--property", "https://site.example/", env=env)
        check("index text report", "1 of 3 URLs indexed" in r.stdout and "INDEXED" in r.stdout)
    finally:
        os.remove(tok)
    r = cli("index", base, "--token", os.path.join(ROOT, "test", "missing.json"))
    check("index without login explains the login step", r.returncode != 0 and "aeo-site-audit login" in r.stderr)

    # login: play the browser's part by calling the loopback redirect with a code
    secret = os.path.join(ROOT, "test", ".client-fixture.json")
    saved = os.path.join(ROOT, "test", ".login-fixture.json")
    with open(secret, "w") as f:
        json.dump({"installed": {"client_id": "id.apps.googleusercontent.com", "client_secret": "s"}}, f)
    e = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "src"), **env)
    proc = subprocess.Popen([sys.executable, "-m", "aeo_site_audit", "login", "--client-secret", secret,
                             "--token", saved, "--no-browser"], stdout=subprocess.PIPE, text=True, env=e)
    try:
        url = ""
        while "accounts.google.com" not in url:
            url = proc.stdout.readline()
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url.strip()).query))
        urllib.request.urlopen(q["redirect_uri"] + "?" + urllib.parse.urlencode({"code": "c", "state": q["state"]})).read()
        proc.wait(timeout=30)
        data = json.load(open(saved))
        check("login saves refresh token with mode 0600", data["refresh_token"] == "fake-refresh"
              and oct(os.stat(saved).st_mode & 0o777) == "0o600" and "webmasters.readonly" in q["scope"])
    finally:
        proc.kill()
        for x in (secret, saved):
            os.path.exists(x) and os.remove(x)

    srv.shutdown()
    print(f"\n{'FAILED: ' + ', '.join(fails) if fails else 'all smoke checks passed'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
