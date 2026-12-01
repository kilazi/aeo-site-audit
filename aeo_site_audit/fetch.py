"""HTTP helpers and page discovery (robots.txt, sitemap.xml, a URL list file)."""
import gzip
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from . import __version__

UA = "aeo-site-audit/%s (+https://github.com/kilazi/aeo-site-audit)" % __version__
TIMEOUT = 30


class Response(object):
    def __init__(self, status, url, headers, body):
        self.status = status
        self.url = url
        self.headers = headers
        self.body = body

    def text(self):
        return self.body.decode("utf-8", "replace")


def get(url, method="GET", timeout=TIMEOUT):
    """Fetch a URL. Never raises for HTTP or network errors: status 0 means no response."""
    req = urllib.request.Request(url, method=method, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
        body = r.read() if method != "HEAD" else b""
        if r.headers.get("Content-Encoding") == "gzip" or (url.endswith(".gz") and body[:2] == b"\x1f\x8b"):
            body = gzip.decompress(body)
        return Response(r.status, r.geturl(), r.headers, body)
    except urllib.error.HTTPError as e:
        return Response(e.code, url, e.headers, b"")
    except Exception as e:  # DNS, TLS, timeout, refused
        return Response(0, url, {}, str(e).encode())


def with_scheme(target):
    """Add https:// to a bare host (http:// for localhost, for local previews)."""
    if "://" in target:
        return target
    local = target.split("/")[0].split(":")[0] in ("localhost", "127.0.0.1")
    return ("http://" if local else "https://") + target


def site_root(target):
    """'example.com', 'https://example.com/blog/' or a sitemap URL -> 'https://example.com'."""
    target = with_scheme(target)
    p = urllib.parse.urlsplit(target)
    return "%s://%s" % (p.scheme, p.netloc)


def parse_sitemap(xml_bytes):
    """Return (page_urls, child_sitemap_urls) from a urlset or sitemapindex document."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return [], []
    locs = [el.text.strip() for el in root.iter() if el.tag.split("}")[-1] == "loc" and el.text]
    if root.tag.split("}")[-1] == "sitemapindex":
        return [], locs
    return locs, []


def sitemaps_from_robots(robots_text):
    return [m.strip() for m in re.findall(r"(?im)^\s*sitemap\s*:\s*(\S+)", robots_text)]


def read_sitemap(url, seen=None, depth=0):
    """Follow a sitemap (and nested sitemap indexes, up to 3 levels). Returns page URLs in order."""
    seen = seen if seen is not None else set()
    if url in seen or depth > 3:
        return []
    seen.add(url)
    r = get(url)
    if r.status != 200:
        return []
    pages, children = parse_sitemap(r.body)
    for c in children:
        pages += read_sitemap(c, seen, depth + 1)
    return pages


def discover(target, urls_file=None, limit=0):
    """Work out which pages to check.

    Returns (root, pages, info) where info records what was found at the site root:
    {"robots": status, "sitemap": url-or-None, "sitemap_urls": n, "llms": status, "llms_url": url}.
    """
    root = site_root(target)
    info = {"robots": 0, "sitemap": None, "sitemap_urls": 0, "llms": 0}
    robots = get(root + "/robots.txt")
    info["robots"] = robots.status
    # a site served under a sub-path (example.com/docs/) keeps its sitemap and llms.txt there too
    path = urllib.parse.urlsplit(with_scheme(target)).path
    base = root + path[:path.rfind("/") + 1] if "/" in path else root + "/"
    bases = [root + "/"] + ([base] if base != root + "/" else [])
    info["llms_url"] = bases[0] + "llms.txt"
    for b in bases:
        st = get(b + "llms.txt").status
        if st == 200 or b == bases[0]:
            info["llms"], info["llms_url"] = st, b + "llms.txt"
        if st == 200:
            break

    if target.split("?")[0].endswith((".xml", ".xml.gz")):
        candidates = [with_scheme(target)]
    else:
        candidates = sitemaps_from_robots(robots.text()) if robots.status == 200 else []
        candidates += [b + n for b in reversed(bases) for n in ("sitemap.xml", "sitemap_index.xml")]
    pages = []
    for sm in candidates:
        found = read_sitemap(sm)
        if found:
            info["sitemap"], info["sitemap_urls"] = sm, len(found)
            pages = found
            break
    if urls_file:
        fh = sys.stdin if urls_file == "-" else open(urls_file)
        pages = [l.strip() for l in fh if l.strip() and not l.lstrip().startswith("#")]
    elif not pages:
        pages = [with_scheme(target)]
    # keep order, drop duplicates
    out, seen = [], set()
    for u in pages:
        if u not in seen:
            seen.add(u)
            out.append(u)
    if limit:
        out = out[:limit]
    return root, out, info
