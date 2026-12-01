"""Google Search Console: one-time OAuth login and read-only URL Inspection.

The only scope requested is webmasters.readonly, so this code cannot submit, remove or change
anything in Search Console.
"""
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
# Overridable so the test suite can point at a local fake; not needed in normal use.
TOKEN_URL = os.environ.get("AEO_GOOGLE_TOKEN_URL", "https://oauth2.googleapis.com/token")
API = os.environ.get("AEO_GSC_API", "https://searchconsole.googleapis.com").rstrip("/")


def default_token_path():
    if os.environ.get("AEO_TOKEN"):
        return os.environ["AEO_TOKEN"]
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "aeo-site-audit", "token.json")


def _post_form(url, fields):
    body = urllib.parse.urlencode(fields).encode()
    try:
        return json.load(urllib.request.urlopen(urllib.request.Request(url, data=body), timeout=30))
    except urllib.error.HTTPError as e:
        sys.exit("token request failed (HTTP %s): %s" % (e.code, e.read().decode("utf-8", "replace")[:300]))


def load_client(path):
    """Read the OAuth client JSON downloaded from Google Cloud (Desktop app type)."""
    d = json.load(open(path))
    c = d.get("installed") or d.get("web") or d
    if not c.get("client_id") or not c.get("client_secret"):
        sys.exit("%s has no client_id/client_secret; download the JSON of a 'Desktop app' OAuth client" % path)
    return c["client_id"], c["client_secret"]


def login(client_secret_path, token_path, open_browser=True):
    client_id, client_secret = load_client(client_secret_path)
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    got = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if "code" in q or "error" in q:
                got.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"aeo-site-audit: login received, you can close this tab.")

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect = "http://127.0.0.1:%d/" % srv.server_port
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    print("Open this URL and allow read-only Search Console access:\n\n  %s\n" % url, file=sys.stderr)
    if open_browser:
        webbrowser.open(url)
    srv.timeout = 2
    deadline = time.time() + 300
    while not got and time.time() < deadline:
        srv.handle_request()
    srv.server_close()
    if not got:
        sys.exit("no answer from the browser within 5 minutes")
    if got.get("error"):
        sys.exit("login refused: %s" % got["error"])
    if got.get("state") != state:
        sys.exit("login answer had the wrong state; try again")
    tok = _post_form(TOKEN_URL, {"code": got["code"], "client_id": client_id, "client_secret": client_secret,
                                 "redirect_uri": redirect, "grant_type": "authorization_code",
                                 "code_verifier": verifier})
    if not tok.get("refresh_token"):
        sys.exit("Google returned no refresh token; remove the app at myaccount.google.com/permissions and retry")
    save_token(token_path, {"client_id": client_id, "client_secret": client_secret,
                            "refresh_token": tok["refresh_token"]})
    print("saved %s" % token_path, file=sys.stderr)


def save_token(path, data):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)


def access_token(token_path):
    if not os.path.exists(token_path):
        sys.exit("no Search Console login at %s\nrun once: aeo-site-audit login --client-secret client_secret.json"
                 % token_path)
    d = json.load(open(token_path))
    refresh = d.get("refresh_token") or (d.get("tokens") or {}).get("refresh_token")
    if not (d.get("client_id") and d.get("client_secret") and refresh):
        sys.exit("%s needs client_id, client_secret and refresh_token" % token_path)
    return _post_form(TOKEN_URL, {"client_id": d["client_id"], "client_secret": d["client_secret"],
                                  "refresh_token": refresh, "grant_type": "refresh_token"})["access_token"]


def _api(tok, path, payload=None):
    req = urllib.request.Request(API + path, data=json.dumps(payload).encode() if payload is not None else None,
                                 headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
    for wait in (5, 20, 60, None):
        try:
            return json.load(urllib.request.urlopen(req, timeout=60))
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503) or wait is None:
                raise SystemExit("Search Console API HTTP %s on %s: %s"
                                 % (e.code, path, e.read().decode("utf-8", "replace")[:300]))
            time.sleep(wait)


def list_properties(tok):
    return [s["siteUrl"] for s in _api(tok, "/webmasters/v3/sites").get("siteEntry", [])]


def pick_property(props, url):
    """Choose the Search Console property that covers url: longest URL-prefix match, else a domain property."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    prefix = [p for p in props if not p.startswith("sc-domain:") and url.startswith(p)]
    if prefix:
        return max(prefix, key=len)
    for p in props:
        if p.startswith("sc-domain:"):
            dom = p.split(":", 1)[1].lower()
            if host == dom or host.endswith("." + dom):
                return p
    return None


def inspect(tok, prop, url):
    r = _api(tok, "/v1/urlInspection/index:inspect", {"inspectionUrl": url, "siteUrl": prop})
    s = r.get("inspectionResult", {}).get("indexStatusResult", {})
    return {"url": url, "verdict": s.get("verdict", ""), "coverage": s.get("coverageState", ""),
            "last_crawl": s.get("lastCrawlTime", ""), "indexed": s.get("verdict") == "PASS"}


def report(root, prop, rows):
    n = sum(1 for r in rows if r["indexed"])
    out = ["%s (%s): %d of %d pages indexed" % (root, prop, n, len(rows)), ""]
    for r in rows:
        out.append("%-11s %s | %s | last crawl %s" % ("INDEXED" if r["indexed"] else "not indexed", r["url"],
                                                     r["coverage"] or r["verdict"] or "?",
                                                     r["last_crawl"] or "never"))
    return "\n".join(out)
