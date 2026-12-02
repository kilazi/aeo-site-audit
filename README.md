# aeo-site-audit
Checks every page of your website for SEO and AI-answer basics, and asks Google Search Console which pages are actually indexed.

![aeo-site-audit run on a made-up site](docs/demo.png)

An audit and index check of a made-up site, as the tool prints them.

```
pipx install git+https://github.com/kilazi/aeo-site-audit
```

`aeo-site-audit audit https://example.com` reads your sitemap and checks each page for title, description, canonical, JSON-LD, FAQ, og tags, plus sitemap, robots.txt and llms.txt. It exits 1 on errors, so it works in CI.
`aeo-site-audit login --client-secret client_secret.json` once, then `aeo-site-audit index https://example.com` lists which pages Google has indexed. This is read-only and never submits anything.
Needs Python 3.9+, and no dependencies. Flags: `--match /blog/`, `--skip faq,nofollow`, `--json`, `--out report.md`.

## Why not Lighthouse or the Search Console UI?
Lighthouse audits one URL at a time and doesn't check JSON-LD types, FAQ markup or llms.txt.
In the Search Console UI you inspect URLs one by one. This tool runs the same URL Inspection API over every URL in your sitemap and prints one line per page.
It has no crawler: it checks exactly the pages your sitemap or a list names, so a run takes seconds.

Apache-2.0. Reusing it? Keep the NOTICE: credit kilazi/aeo-site-audit.

More: https://kilazi.com/wiki/aeo-site-audit/ · by kilazi
