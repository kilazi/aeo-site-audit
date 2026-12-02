"""Audit live pages for SEO and answer-engine (AEO) basics.

Each finding has a check id, a level (error or warn) and a message. Errors make the
command exit 1; warnings only do with --strict. Any check id can be skipped with --skip.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import re
import urllib.parse
from html.parser import HTMLParser

from .fetch import get, host, origin

OG_KEYS = ("og:title", "og:description", "og:image", "og:url", "twitter:card")


class PageParser(HTMLParser):
    """Collects the head tags, headings, images, links and JSON-LD blocks of one HTML page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lang = None
        self.title = None
        self.meta = {}
        self.canonical = None
        self.h1 = self.h2 = 0
        self.imgs_no_alt = []
        self.links = []
        self.jsonld = []
        self._in_title = self._in_ld = False
        self._buf = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "html":
            self.lang = a.get("lang")
        elif tag == "title" and self.title is None:
            self._in_title, self._buf = True, []
        elif tag == "meta":
            key = (a.get("name") or a.get("property") or "").lower()
            if key and key not in self.meta:
                self.meta[key] = a.get("content", "")
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.canonical = self.canonical or a.get("href")
        elif tag == "h1":
            self.h1 += 1
        elif tag == "h2":
            self.h2 += 1
        elif tag == "img" and "alt" not in a:
            self.imgs_no_alt.append(a.get("src", "")[:80])
        elif tag == "a" and a.get("href"):
            self.links.append((a["href"], a.get("rel", "").lower()))
        elif tag == "script" and a.get("type", "").lower() == "application/ld+json":
            self._in_ld, self._buf = True, []

    def handle_endtag(self, tag):
        if tag == "title" and self._in_title:
            self.title, self._in_title = "".join(self._buf).strip(), False
        elif tag == "script" and self._in_ld:
            self.jsonld.append("".join(self._buf))
            self._in_ld = False

    def handle_data(self, data):
        if self._in_title or self._in_ld:
            self._buf.append(data)


def jsonld_types(blocks):
    """All @type values found in the JSON-LD blocks (follows @graph and nested lists)."""
    types = set()

    def walk(x):
        if isinstance(x, list):
            for i in x:
                walk(i)
        elif isinstance(x, dict):
            t = x.get("@type")
            for v in (t if isinstance(t, list) else [t]):
                if isinstance(v, str):
                    types.add(v)
            for k in ("@graph", "mainEntity", "itemListElement"):
                if k in x:
                    walk(x[k])

    for b in blocks:
        walk(json.loads(b))
    return types


def audit_page(url, resp, cfg):
    """Findings for one fetched page: a list of (check, level, message)."""
    out = []

    def add(check, level, msg):
        out.append((check, level, msg))

    if resp.status != 200:
        add("http", "error", f"HTTP {resp.status or 'unreachable'}")
        return out
    p = PageParser()
    try:
        p.feed(resp.body)
    except Exception as e:  # malformed HTML should not stop the run
        add("html", "error", f"HTML parse failed: {e}")
        return out
    m = p.meta
    robots = (m.get("robots", "") + " " + resp.headers.get("x-robots-tag", "")).lower()
    if "noindex" in robots:
        add("noindex", "error", "page is noindex")
    if not p.title:
        add("title", "error", "missing <title>")
    elif len(p.title) > cfg["title_max"]:
        add("title", "error", f"title {len(p.title)} chars (max {cfg['title_max']})")
    d = m.get("description")
    if not d:
        add("description", "error", "missing meta description")
    elif not cfg["desc_min"] <= len(d) <= cfg["desc_max"]:
        add("description", "error", f"description {len(d)} chars (want {cfg['desc_min']}-{cfg['desc_max']})")
    canon = urllib.parse.urljoin(url, p.canonical) if p.canonical else None
    if not canon:
        add("canonical", "error", "missing canonical")
    elif canon != url:
        add("canonical", "error", f"canonical points to {canon}")
    if p.h1 != 1:
        add("h1", "error", f"{p.h1} <h1> tags (want 1)")
    if not p.h2:
        add("h2", "warn", "no <h2> headings")
    if not p.lang:
        add("lang", "error", "no <html lang>")
    if "viewport" not in m:
        add("viewport", "error", "no viewport meta")
    missing = [k for k in OG_KEYS if k not in m]
    if missing:
        add("og", "error", "missing " + ", ".join(missing))
    types = set()
    if not p.jsonld:
        add("jsonld", "error", "no JSON-LD")
    else:
        try:
            types = jsonld_types(p.jsonld)
        except ValueError as e:
            add("jsonld", "error", f"JSON-LD invalid: {e}")
    need = [t for t in cfg["require_types"] if t not in types]
    if p.jsonld and need:
        add("jsonld", "error", "JSON-LD lacks " + ", ".join(need))
    if "FAQPage" not in types:
        add("faq", "warn", "no FAQPage JSON-LD")
    for src in p.imgs_no_alt:
        add("img-alt", "warn", f"img without alt: {src}")
    own = cfg["own"]
    for href, rel in p.links:
        if re.match(r"https?://", href):
            h = host(href)
            if not any(h == d or h.endswith("." + d) for d in own) and not {"nofollow", "ugc", "sponsored"} & set(rel.split()):
                add("nofollow", "warn", f"external link without nofollow: {href[:90]}")
    og = m.get("og:image")
    if og and cfg["check_og_image"]:
        r = get(og, method="HEAD", timeout=20)
        if r.status in (403, 405, 0):
            r = get(og, timeout=20)
        if r.status != 200:
            add("og-image", "error", f"og:image HTTP {r.status or 'unreachable'}: {og}")
    return out


def audit_site(site):
    """Site-wide files: sitemap.xml, robots.txt, llms.txt."""
    base, out = origin(site), []
    for path, check, level in (("/sitemap.xml", "sitemap", "error"), ("/robots.txt", "robots", "warn"), ("/llms.txt", "llms", "warn")):
        r = get(base + path)
        if r.status != 200:
            out.append((check, level, f"{path} HTTP {r.status or 'unreachable'}"))
        elif check == "robots" and "sitemap:" not in r.body.lower():
            out.append(("robots", "warn", "robots.txt does not list a Sitemap"))
    return out


def run(site, urls, cfg, workers=8):
    """Fetch and audit every URL in parallel. Returns {'site': [...], 'pages': {url: [...]}}."""
    with cf.ThreadPoolExecutor(workers) as ex:
        resps = dict(zip(urls, ex.map(get, urls)))
        results = dict(zip(urls, ex.map(lambda u: audit_page(u, resps[u], cfg), urls)))
    skip = cfg["skip"]
    keep = lambda fs: [f for f in fs if f[0] not in skip]
    return {"site": keep(audit_site(site)), "pages": {u: keep(f) for u, f in results.items()}}


def render(site, report, color=False):
    """Human-readable report."""
    tag = {"error": "ERR ", "warn": "WARN"}
    if color:
        tag = {"error": "\033[31mERR \033[0m", "warn": "\033[33mWARN\033[0m"}
    ok = "\033[32mok\033[0m" if color else "ok"
    base = origin(site)
    lines = [f"aeo-site-audit {base}: {len(report['pages'])} pages", ""]
    lines.append(f"site  {ok if not report['site'] else ''}")
    for c, lv, msg in report["site"]:
        lines.append(f"  {tag[lv]} {c}: {msg}")
    for u, fs in report["pages"].items():
        path = u[len(base):] if u.startswith(base) else u
        lines.append(f"{path or '/'}  {ok if not fs else ''}".rstrip())
        for c, lv, msg in fs:
            lines.append(f"  {tag[lv]} {c}: {msg}")
    allf = report["site"] + [f for fs in report["pages"].values() for f in fs]
    e = sum(1 for f in allf if f[1] == "error")
    w = len(allf) - e
    lines += ["", f"{len(report['pages'])} pages, {e} errors, {w} warnings"]
    return "\n".join(lines)
