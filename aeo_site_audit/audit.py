"""Check each page for the SEO and answer-engine basics.

Errors make the run exit 1. Warnings are printed but do not fail the run unless --strict.
"""
import concurrent.futures as cf
import html
import json
import re
import urllib.parse
from html.parser import HTMLParser

from .fetch import get

OG_KEYS = ("og:title", "og:description", "og:image", "og:url")


class PageParser(HTMLParser):
    """Collects the tags the checks need. Tolerant of broken markup."""

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.lang = None
        self.title = None
        self._in_title = False
        self._title_parts = []
        self.meta = {}  # name/property (lowercase) -> content
        self.canonical = None
        self.h1 = 0
        self.h2 = 0
        self.ldjson = []
        self._in_ld = False
        self._ld_parts = []
        self.imgs_no_alt = []
        self.links = []  # (href, rel)

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "html" and self.lang is None:
            self.lang = a.get("lang", "")
        elif tag == "title" and self.title is None:
            self._in_title = True
        elif tag == "meta":
            key = (a.get("name") or a.get("property") or "").lower()
            if key and key not in self.meta:
                self.meta[key] = a.get("content", "")
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split() and self.canonical is None:
            self.canonical = a.get("href", "")
        elif tag == "h1":
            self.h1 += 1
        elif tag == "h2":
            self.h2 += 1
        elif tag == "script" and a.get("type", "").lower().strip() == "application/ld+json":
            self._in_ld = True
            self._ld_parts = []
        elif tag == "img" and "alt" not in a:
            self.imgs_no_alt.append(a.get("src", "")[:80])
        elif tag == "a" and a.get("href"):
            self.links.append((a["href"], a.get("rel", "").lower()))

    def handle_endtag(self, tag):
        if tag == "title" and self._in_title:
            self._in_title = False
            self.title = "".join(self._title_parts).strip()
        elif tag == "script" and self._in_ld:
            self._in_ld = False
            self.ldjson.append("".join(self._ld_parts))

    def handle_data(self, data):
        if self._in_title:
            self._title_parts.append(data)
        elif self._in_ld:
            self._ld_parts.append(data)


def ld_types(doc):
    """Top-level @types of a JSON-LD document (the root object, a root list, or @graph items)."""
    out = set()
    items = doc if isinstance(doc, list) else [doc]
    for n in list(items):
        if isinstance(n, dict) and isinstance(n.get("@graph"), list):
            items = items + n["@graph"]
    for n in items:
        if isinstance(n, dict):
            t = n.get("@type")
            if isinstance(t, str):
                out.add(t)
            elif isinstance(t, list):
                out.update(x for x in t if isinstance(x, str))
    return out


def faq_problems(nodes):
    """Return a list of problems with any FAQPage block (empty when fine or absent)."""
    probs = []

    def walk(n):
        if isinstance(n, list):
            for x in n:
                walk(x)
        elif isinstance(n, dict):
            t = n.get("@type")
            if t == "FAQPage" or (isinstance(t, list) and "FAQPage" in t):
                qs = n.get("mainEntity")
                qs = qs if isinstance(qs, list) else [qs] if qs else []
                if not qs:
                    probs.append("FAQPage has no questions")
                for q in qs:
                    if not isinstance(q, dict) or not q.get("name"):
                        probs.append("FAQPage question without name")
                        continue
                    ans = q.get("acceptedAnswer")
                    if not isinstance(ans, dict) or not str(ans.get("text", "")).strip():
                        probs.append("FAQPage question without answer: %s" % str(q.get("name"))[:60])
            for v in n.values():
                if isinstance(v, (dict, list)):
                    walk(v)

    walk(nodes)
    return probs


def norm_url(u):
    p = urllib.parse.urlsplit(u)
    return urllib.parse.urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path or "/", p.query, ""))


def check_page(url, opts, image_cache):
    res = {"url": url, "status": 0, "errors": [], "warnings": [], "types": [], "title_len": 0, "desc_len": 0}
    E, W = res["errors"].append, res["warnings"].append
    r = get(url)
    res["status"] = r.status
    if r.status != 200:
        E("HTTP %s" % (r.status or "no response"))
        return res
    if norm_url(r.url) != norm_url(url):
        W("redirects to %s" % r.url)
    ctype = (r.headers.get("Content-Type") or "") if r.headers else ""
    if ctype and "html" not in ctype.lower():
        W("not HTML (%s), skipped" % ctype.split(";")[0])
        return res
    p = PageParser()
    try:
        p.feed(r.text())
        p.close()
    except Exception as e:
        E("HTML parse failed: %s" % e)
        return res

    robots = (p.meta.get("robots", "") + " " + (r.headers.get("X-Robots-Tag") or "")).lower()
    if "noindex" in robots:
        E("noindex")

    if not p.title:
        E("missing <title>")
    else:
        res["title_len"] = len(html.unescape(p.title))
        if res["title_len"] > opts.title_max:
            E("title length %d (max %d)" % (res["title_len"], opts.title_max))

    d = p.meta.get("description")
    if not d:
        E("missing meta description")
    else:
        res["desc_len"] = len(d.strip())
        if not opts.desc_min <= res["desc_len"] <= opts.desc_max:
            E("description length %d (want %d-%d)" % (res["desc_len"], opts.desc_min, opts.desc_max))

    if not p.canonical:
        E("missing canonical")
    else:
        canon = urllib.parse.urljoin(r.url, p.canonical)
        if norm_url(canon) != norm_url(url):
            E("canonical points to %s" % canon)

    if p.h1 != 1:
        E("%d <h1> (want 1)" % p.h1)
    if p.h2 == 0:
        W("no <h2>")
    if not p.lang:
        E("missing <html lang>")
    if "viewport" not in p.meta:
        E("missing viewport meta")

    gone = [k for k in OG_KEYS + ("twitter:card",) if not p.meta.get(k)]
    if gone:
        W("missing " + ", ".join(gone))

    types = set()
    for raw in p.ldjson:
        try:
            doc = json.loads(raw)
        except ValueError as e:
            E("invalid JSON-LD: %s" % e)
            continue
        types |= ld_types(doc)
        for prob in faq_problems(doc):
            E(prob)
    res["types"] = sorted(types)
    if not p.ldjson:
        W("no JSON-LD")
    missing = [t for t in opts.require_types if t not in types]
    if missing:
        E("JSON-LD lacks %s" % ", ".join(missing))

    for src in p.imgs_no_alt[:5]:
        W("img without alt: %s" % src)
    if len(p.imgs_no_alt) > 5:
        W("%d more img without alt" % (len(p.imgs_no_alt) - 5))

    if opts.nofollow:
        for href, rel in p.links:
            host = urllib.parse.urlsplit(urllib.parse.urljoin(r.url, href)).hostname or ""
            if not href.startswith(("http://", "https://")) or not host:
                continue
            own = any(host == h or host.endswith("." + h) for h in opts.own)
            if not own and "nofollow" not in rel:
                W("external link without nofollow: %s" % href[:90])

    og = p.meta.get("og:image")
    if og:
        og = urllib.parse.urljoin(r.url, og)
        if og not in image_cache:
            st = get(og, method="HEAD", timeout=20).status
            if st in (0, 403, 405):
                st = get(og, timeout=20).status
            image_cache[og] = st
        if image_cache[og] != 200:
            W("og:image not reachable (%s): %s" % (image_cache[og] or "no response", og))
    return res


def run(pages, opts):
    cache = {}
    with cf.ThreadPoolExecutor(max(1, opts.workers)) as ex:
        return list(ex.map(lambda u: check_page(u, opts, cache), pages))


def site_findings(root, info):
    """Site-wide checks. Returns (errors, warnings, lines-for-report)."""
    errs, warns, lines = [], [], []
    if info["robots"] == 200:
        lines.append("ok    robots.txt")
    else:
        warns.append("robots.txt missing (HTTP %s)" % (info["robots"] or "no response"))
        lines.append("warn  robots.txt missing")
    if info["sitemap"]:
        lines.append("ok    sitemap %s (%d URLs)" % (info["sitemap"], info["sitemap_urls"]))
    else:
        errs.append("no sitemap found (robots.txt Sitemap:, /sitemap.xml, /sitemap_index.xml)")
        lines.append("error no sitemap found")
    if info["llms"] == 200:
        lines.append("ok    llms.txt %s" % info["llms_url"])
    else:
        warns.append("llms.txt missing")
        lines.append("warn  llms.txt missing (%s)" % info["llms_url"])
    return errs, warns, lines


def report(root, info, results, show_ok=False):
    s_err, s_warn, lines = site_findings(root, info)
    out = ["%s: %d pages checked" % (root, len(results)), ""] + ["  " + l for l in lines] + [""]
    n_err = len(s_err) + sum(len(r["errors"]) for r in results)
    n_warn = len(s_warn) + sum(len(r["warnings"]) for r in results)
    faq = sum(1 for r in results if "FAQPage" in r["types"])
    clean = 0
    for r in results:
        short = r["url"][len(root):] or "/" if r["url"].startswith(root) else r["url"]
        if not r["errors"] and not r["warnings"]:
            clean += 1
            if not show_ok:
                continue
        head = short if r["status"] != 200 else "%s  title %d · desc %d · JSON-LD %s" % (
            short, r["title_len"], r["desc_len"], " ".join(r["types"]) or "none")
        out.append(head)
        out += ["  error %s" % e for e in r["errors"]]
        out += ["  warn  %s" % w for w in r["warnings"]]
    if clean and not show_ok:
        out.append("%d page(s) with no findings (--all to list them)" % clean)
    out += ["", "%d errors, %d warnings · FAQPage on %d of %d pages" % (n_err, n_warn, faq, len(results))]
    return "\n".join(out), n_err, n_warn
