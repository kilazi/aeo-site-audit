"""HTTP helpers and page-list discovery (sitemap, page file or explicit URLs)."""
from __future__ import annotations

import gzip
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from . import __version__

UA = f"aeo-site-audit/{__version__} (+https://github.com/kilazi/aeo-site-audit)"


class Response:
    def __init__(self, status: int, body: str, headers: dict, url: str):
        self.status, self.body, self.headers, self.url = status, body, headers, url


def get(url: str, method: str = "GET", timeout: int = 30) -> Response:
    """Fetch a URL. Never raises for HTTP or network errors: status 0 means unreachable."""
    req = urllib.request.Request(url, method=method, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read() if method != "HEAD" else b""
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            headers = {k.lower(): v for k, v in r.headers.items()}
            return Response(r.status, raw.decode("utf-8", "replace"), headers, r.geturl())
    except urllib.error.HTTPError as e:
        return Response(e.code, "", {k.lower(): v for k, v in (e.headers or {}).items()}, url)
    except Exception:
        return Response(0, "", {}, url)


def origin(url: str) -> str:
    p = urllib.parse.urlsplit(url if "://" in url else "https://" + url)
    return f"{p.scheme}://{p.netloc}"


def host(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower().split(":")[0]


def sitemap_urls(url: str, depth: int = 0) -> list:
    """Page URLs listed in a sitemap; follows sitemap index files up to three levels."""
    r = get(url)
    if r.status != 200 or not r.body.strip():
        return []
    try:
        root = ET.fromstring(r.body.strip().encode("utf-8"))
    except ET.ParseError:
        return []
    locs = [el.text.strip() for el in root.iter() if el.tag.split("}")[-1] == "loc" and el.text]
    if root.tag.split("}")[-1] == "sitemapindex":
        out = []
        if depth < 3:
            for loc in locs:
                out += sitemap_urls(loc, depth + 1)
        return out
    return locs


def read_page_file(path: str) -> list:
    """One URL per line (blank lines and # comments skipped), or a JSON list of URLs."""
    text = open(path, encoding="utf-8").read()
    if text.lstrip().startswith("["):
        return [str(u) for u in json.loads(text)]
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]


def resolve_pages(site: str, pages=None, page_file=None, sitemap=None, match=None, limit=0) -> list:
    """The URL list to work on: explicit URLs, else a page file, else the sitemap (default <site>/sitemap.xml)."""
    base = origin(site)
    if pages:
        urls = list(pages)
    elif page_file:
        urls = read_page_file(page_file)
    else:
        urls = sitemap_urls(sitemap or base + "/sitemap.xml")
    urls = [urllib.parse.urljoin(base + "/", u) for u in urls]
    if match:
        rx = re.compile(match)
        urls = [u for u in urls if rx.search(u)]
    seen, out = set(), []
    for u in urls:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out[:limit] if limit else out
