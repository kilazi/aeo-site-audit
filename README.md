# aeo-site-audit
Checks every page of your site for the SEO and AI-answer basics, and asks Google Search Console which pages are actually indexed.

![aeo-site-audit on a made-up blog](docs/audit.png)

A real run on the made-up test site in `test/site`.

```
pipx install git+https://github.com/kilazi/aeo-site-audit
```

`aeo-site-audit audit example.com` reads your sitemap and checks each page: title, description, canonical, one h1, JSON-LD (FAQPage answers included), og/twitter tags, image alt, plus robots.txt, sitemap and llms.txt. No login needed. Exit 1 on errors, so it works in CI.
Index status, read-only: `aeo-site-audit login --client-secret client_secret.json` once (a Desktop OAuth client from Google Cloud), then `aeo-site-audit index example.com`.
Python 3.8+, no dependencies. `--json`, `--urls FILE`, `--require BlogPosting,FAQPage`, `--nofollow`: see `--help`.

## Why not Lighthouse or the Search Console UI?
Lighthouse's SEO audit runs on one URL at a time in headless Chrome. It does not read your sitemap, check FAQPage answers or look for llms.txt.
Search Console's URL Inspection tool in the browser checks one URL at a time. `index` calls the same API for every URL in your sitemap and asks only for the read-only scope.
aeo-site-audit is plain HTTP and standard-library Python. It fetches each page once and does not run JavaScript, so it sees what a crawler without a browser sees.

Apache-2.0. Reusing it? Keep the NOTICE: credit kilazi/aeo-site-audit.

More: https://kilazi.com/wiki/aeo-site-audit/ · by kilazi
