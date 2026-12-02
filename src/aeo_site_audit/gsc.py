"""Google Search Console: one-time OAuth login and the read-only URL Inspection API.

The login uses Google's installed-app flow (loopback redirect + PKCE) with your own
"Desktop app" OAuth client, and asks only for the read-only Search Console scope.
The refresh token is stored in a 0600 JSON file; nothing is ever submitted to Search Console.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = os.environ.get("AEO_TOKEN_ENDPOINT", "https://oauth2.googleapis.com/token")
INSPECT_URL = os.environ.get("AEO_GSC_ENDPOINT", "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect")


def default_token_path() -> str:
    if os.environ.get("AEO_TOKEN"):
        return os.environ["AEO_TOKEN"]
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "aeo-site-audit", "token.json")


def _post(url, fields):
    body = urllib.parse.urlencode(fields).encode()
    try:
        return json.load(urllib.request.urlopen(url, body, timeout=30))
    except urllib.error.HTTPError as e:
        sys.exit(f"token request failed: HTTP {e.code} {e.read().decode('utf-8', 'replace')[:300]}")


def login(client_secret_path: str, token_path: str, open_browser: bool = True) -> None:
    """Run the browser consent once and save client id, secret and refresh token to token_path."""
    raw = json.load(open(client_secret_path))
    c = raw.get("installed") or raw.get("web") or raw
    cid, csecret = c["client_id"], c.get("client_secret", "")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    got = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
            if "code" in q or "error" in q:
                got.update(q)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"aeo-site-audit: login received, you can close this tab.")

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{srv.server_address[1]}/"
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    print("Open this URL to allow read-only Search Console access:\n\n  " + url + "\n", flush=True)
    if open_browser:
        webbrowser.open(url)
    srv.timeout = 300
    deadline = time.time() + 300
    while "code" not in got and "error" not in got and time.time() < deadline:
        srv.handle_request()
    srv.server_close()
    if got.get("state") != state or "code" not in got:
        sys.exit("login failed: " + got.get("error", "no code received (timed out or state mismatch)"))
    tok = _post(TOKEN_URL, {"client_id": cid, "client_secret": csecret, "code": got["code"],
                            "code_verifier": verifier, "redirect_uri": redirect, "grant_type": "authorization_code"})
    if "refresh_token" not in tok:
        sys.exit("login failed: Google returned no refresh token")
    os.makedirs(os.path.dirname(os.path.abspath(token_path)), exist_ok=True)
    fd = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"client_id": cid, "client_secret": csecret, "refresh_token": tok["refresh_token"]}, f)
    print(f"saved {token_path}")


def access_token(token_path: str) -> str:
    """A fresh access token: $AEO_ACCESS_TOKEN if set, else refreshed from the saved login."""
    if os.environ.get("AEO_ACCESS_TOKEN"):
        return os.environ["AEO_ACCESS_TOKEN"]
    if not os.path.exists(token_path):
        sys.exit(f"no login found at {token_path}\n"
                 "run once: aeo-site-audit login --client-secret client_secret.json")
    d = json.load(open(token_path))
    rt = d.get("refresh_token") or d.get("tokens", {}).get("refresh_token")
    return _post(TOKEN_URL, {"client_id": d["client_id"], "client_secret": d.get("client_secret", ""),
                             "refresh_token": rt, "grant_type": "refresh_token"})["access_token"]


def inspect(token: str, url: str, prop: str) -> dict:
    """URL Inspection result for one URL; retries on rate limits and server errors."""
    q = json.dumps({"inspectionUrl": url, "siteUrl": prop}).encode()
    req = urllib.request.Request(INSPECT_URL, data=q, headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json"})
    for wait in (5, 20, 60, 0):
        try:
            r = json.load(urllib.request.urlopen(req, timeout=60))
            return r.get("inspectionResult", {}).get("indexStatusResult", {})
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and wait:
                time.sleep(wait)
                continue
            msg = e.read().decode("utf-8", "replace")
            try:
                msg = json.loads(msg)["error"]["message"]
            except Exception:
                msg = msg[:200]
            return {"verdict": "ERROR", "coverageState": f"HTTP {e.code}: {msg}"}
    return {"verdict": "ERROR", "coverageState": "retries exhausted"}


def run(urls, prop, token_path):
    tok = access_token(token_path)
    rows = []
    for u in urls:
        r = inspect(tok, u, prop)
        rows.append({"url": u, "indexed": r.get("verdict") == "PASS", "verdict": r.get("verdict", ""),
                     "coverage": r.get("coverageState", ""), "last_crawl": r.get("lastCrawlTime", "")})
    return rows


def render(prop, rows):
    n = sum(r["indexed"] for r in rows)
    lines = [f"# index check: {prop}", "", f"{n} of {len(rows)} URLs indexed", ""]
    for r in rows:
        tag = "INDEXED" if r["indexed"] else ("ERROR  " if r["verdict"] == "ERROR" else "not yet")
        lines.append(f"- {tag} | {r['url']} | {r['coverage'] or '-'} | last crawl {r['last_crawl'] or 'never'}")
    return "\n".join(lines)
