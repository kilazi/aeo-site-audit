"""Command line: audit, login, index."""
import argparse
import json
import os
import sys
import urllib.parse

from . import __version__, audit, fetch, gsc


def _split(values):
    out = []
    for v in values or []:
        out += [x.strip() for x in v.split(",") if x.strip()]
    return out


def add_target(p):
    p.add_argument("site", help="site (example.com), start URL, or sitemap URL")
    p.add_argument("--urls", metavar="FILE", help="check these URLs instead of the sitemap (one per line, - for stdin)")
    p.add_argument("--limit", type=int, default=0, help="check at most N pages")
    p.add_argument("--json", action="store_true", help="print JSON instead of text")
    p.add_argument("--out", metavar="FILE", help="also write the report to FILE")


def emit(text, args):
    print(text)
    if args.out:
        with open(args.out, "w") as f:
            f.write(text + "\n")


def cmd_audit(args):
    own = _split(args.own) or _split([os.environ.get("AEO_OWN_DOMAINS", "")])
    root, pages, info = fetch.discover(args.site, args.urls, args.limit)
    host = urllib.parse.urlsplit(root).hostname or ""
    args.own = own or [host[4:] if host.startswith("www.") else host]
    args.require_types = _split(args.require)
    results = audit.run(pages, args)
    text, n_err, n_warn = audit.report(root, info, results, show_ok=args.all)
    if args.json:
        s_err, s_warn, _ = audit.site_findings(root, info)
        text = json.dumps({"site": root, "site_info": info, "site_errors": s_err, "site_warnings": s_warn,
                           "pages": results, "errors": n_err, "warnings": n_warn}, indent=1)
    emit(text, args)
    return 1 if n_err or (args.strict and n_warn) else 0


def cmd_login(args):
    gsc.login(args.client_secret, args.token, open_browser=not args.no_browser)
    return 0


def cmd_index(args):
    root, pages, _ = fetch.discover(args.site, args.urls, args.limit)
    tok = gsc.access_token(args.token)
    prop = args.property
    if not prop:
        props = gsc.list_properties(tok)
        prop = gsc.pick_property(props, pages[0])
        if not prop:
            sys.exit("no Search Console property of this account covers %s\nproperties: %s\npass --property"
                     % (pages[0], ", ".join(props) or "none"))
    rows = []
    for i, u in enumerate(pages, 1):
        rows.append(gsc.inspect(tok, prop, u))
        if not args.json:
            print("\r%d/%d" % (i, len(pages)), end="", file=sys.stderr, flush=True)
    if not args.json:
        print("\r", end="", file=sys.stderr)
    if args.json:
        text = json.dumps({"site": root, "property": prop, "indexed": sum(r["indexed"] for r in rows),
                           "pages": rows}, indent=1)
    else:
        text = gsc.report(root, prop, rows)
    emit(text, args)
    return 0


def build():
    ap = argparse.ArgumentParser(prog="aeo-site-audit", description="SEO/AEO basics audit and Search Console "
                                 "index check for any site.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")

    a = sub.add_parser("audit", help="check every page for SEO/AEO basics (no login needed)")
    add_target(a)
    a.add_argument("--require", action="append", metavar="TYPES",
                   help="JSON-LD @types every page must have, e.g. BlogPosting,FAQPage")
    a.add_argument("--nofollow", action="store_true", help="warn on external links without rel=nofollow")
    a.add_argument("--own", action="append", metavar="DOMAINS",
                   help="domains that count as your own for --nofollow (default: the site's; env AEO_OWN_DOMAINS)")
    a.add_argument("--title-max", type=int, default=60)
    a.add_argument("--desc-min", type=int, default=70)
    a.add_argument("--desc-max", type=int, default=160)
    a.add_argument("--workers", type=int, default=8)
    a.add_argument("--all", action="store_true", help="list pages with no findings too")
    a.add_argument("--strict", action="store_true", help="exit 1 on warnings as well")
    a.set_defaults(fn=cmd_audit)

    tok_help = "token file (default: %s; env AEO_TOKEN)" % gsc.default_token_path()
    l = sub.add_parser("login", help="one-time Google login for the index check (read-only scope)")
    l.add_argument("--client-secret", required=True, metavar="FILE",
                   help="OAuth client JSON (Desktop app) downloaded from Google Cloud")
    l.add_argument("--token", default=gsc.default_token_path(), help=tok_help)
    l.add_argument("--no-browser", action="store_true", help="print the URL instead of opening a browser")
    l.set_defaults(fn=cmd_login)

    i = sub.add_parser("index", help="ask Search Console which pages are indexed (read-only)")
    add_target(i)
    i.add_argument("--property", help="Search Console property, e.g. sc-domain:example.com (default: auto)")
    i.add_argument("--token", default=gsc.default_token_path(), help=tok_help)
    i.set_defaults(fn=cmd_index)
    return ap


def main(argv=None):
    ap = build()
    args = ap.parse_args(argv)
    if not getattr(args, "fn", None):
        ap.print_help()
        sys.exit(2)
    try:
        sys.exit(args.fn(args))
    except KeyboardInterrupt:
        sys.exit(130)
