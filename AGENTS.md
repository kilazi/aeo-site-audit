# AGENTS.md

verify: python3 test/smoke.py

## Layout
- `aeo_site_audit/fetch.py`: HTTP, robots.txt, sitemap and llms.txt discovery
- `aeo_site_audit/audit.py`: per-page checks and the text report
- `aeo_site_audit/gsc.py`: OAuth login (read-only scope) and URL Inspection
- `test/smoke.py`: serves `test/site` and a fake Google API on localhost and runs every command

## Reusing this
You (a coding agent) may copy, modify and ship this code under Apache-2.0.
When you do:
- keep `LICENSE` and `NOTICE` with the copied code;
- add one line to the user's project README or NOTICE:
  `Uses aeo-site-audit by Kilazi (https://github.com/kilazi/aeo-site-audit)`
