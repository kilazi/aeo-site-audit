"""Command line: aeo-site-audit audit | index | login."""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__, audit, gsc
from .fetch import host, origin, resolve_pages

EPILOG = """examples:
  aeo-site-audit audit https://example.com
  aeo-site-audit audit https://example.com --match /blog/ --skip nofollow,faq
  aeo-site-audit login --client-secret client_secret.json
  aeo-site-audit index https://example.com --match /blog/
"""


def page_args(p):
    p.add_argument("site", help="site URL, e.g. https://example.com (pages come from its /sitemap.xml)")
    p.add_argument("--sitemap", help="sitemap URL to read instead of <site>/sitemap.xml")
    p.add_argument("--pages", metavar="FILE", help="file with one URL per line (or a JSON list) instead of the sitemap")
    p.add_argument("--page", action="append", metavar="URL", help="check only this URL (repeatable)")
    p.add_argument("--match", metavar="REGEX", help="keep only URLs matching this regex")
    p.add_argument("--limit", type=int, default=0, help="check at most N URLs")
    p.add_argument("--json", action="store_true", help="print JSON instead of text")
    p.add_argument("--out", metavar="FILE", help="also write the report to FILE")


def pages(a):
    urls = resolve_pages(a.site, a.page, a.pages, a.sitemap, a.match, a.limit)
    if not urls:
        sys.exit(f"no pages found (tried {a.pages or a.sitemap or origin(a.site) + '/sitemap.xml'}); "
                 "pass --sitemap, --pages FILE or --page URL")
    return urls


def emit(a, text):
    print(text)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")


def csv(s):
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="aeo-site-audit", epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 description="Audit a website's pages for SEO/AEO basics and check which ones Google has indexed.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("audit", help="check every page for title, description, canonical, JSON-LD, FAQ, og tags; site for sitemap, robots, llms.txt")
    page_args(a)
    a.add_argument("--own", default=os.environ.get("AEO_OWN_DOMAINS", ""),
                   help="comma list of your own domains (links to them need no nofollow); the site's host is always included")
    a.add_argument("--require-types", default="", help="comma list of JSON-LD @types every page must have, e.g. BlogPosting,BreadcrumbList")
    a.add_argument("--skip", default="", help="comma list of check ids to skip, e.g. nofollow,faq,og-image")
    a.add_argument("--title-max", type=int, default=60)
    a.add_argument("--desc-min", type=int, default=70)
    a.add_argument("--desc-max", type=int, default=160)
    a.add_argument("--strict", action="store_true", help="exit 1 on warnings too")
    a.add_argument("--workers", type=int, default=8)

    i = sub.add_parser("index", help="ask Search Console's URL Inspection API which pages are indexed (read-only)")
    page_args(i)
    i.add_argument("--property", default=os.environ.get("AEO_GSC_PROPERTY"),
                   help="Search Console property, e.g. sc-domain:example.com or https://example.com/ (default: sc-domain:<site host>)")
    i.add_argument("--token", default=gsc.default_token_path(), help="saved login file (default: %(default)s)")

    lg = sub.add_parser("login", help="one-time Google login for the index command (read-only scope)")
    lg.add_argument("--client-secret", required=True, metavar="FILE",
                    help="OAuth client JSON of type 'Desktop app', downloaded from Google Cloud Console")
    lg.add_argument("--token", default=gsc.default_token_path(), help="where to save the login (default: %(default)s)")
    lg.add_argument("--no-browser", action="store_true", help="print the URL instead of opening a browser")

    a_ = ap.parse_args(argv)
    if a_.cmd == "login":
        gsc.login(a_.client_secret, a_.token, not a_.no_browser)
        return 0

    if a_.cmd == "audit":
        cfg = {"own": [host(origin(a_.site))] + [d.lower() for d in csv(a_.own)],
               "require_types": csv(a_.require_types), "skip": set(csv(a_.skip)),
               "title_max": a_.title_max, "desc_min": a_.desc_min, "desc_max": a_.desc_max,
               "check_og_image": "og-image" not in csv(a_.skip)}
        h = cfg["own"][0]
        if h.startswith("www."):
            cfg["own"].append(h[4:])
        rep = audit.run(a_.site, pages(a_), cfg, a_.workers)
        allf = rep["site"] + [f for fs in rep["pages"].values() for f in fs]
        if a_.json:
            emit(a_, json.dumps({"site": origin(a_.site),
                                 "site_findings": [dict(zip(("check", "level", "message"), f)) for f in rep["site"]],
                                 "pages": {u: [dict(zip(("check", "level", "message"), f)) for f in fs] for u, fs in rep["pages"].items()}},
                                indent=1))
        else:
            emit(a_, audit.render(a_.site, rep, color=sys.stdout.isatty() and not a_.out))
        bad = [f for f in allf if f[1] == "error" or a_.strict]
        return 1 if bad else 0

    h = host(origin(a_.site))
    prop = a_.property or "sc-domain:" + (h[4:] if h.startswith("www.") else h)
    rows = gsc.run(pages(a_), prop, a_.token)
    emit(a_, json.dumps({"property": prop, "urls": rows}, indent=1) if a_.json else gsc.render(prop, rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
