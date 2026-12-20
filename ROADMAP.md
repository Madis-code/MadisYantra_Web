# Roadmap: MadisYantra_Web

The website's part of the plan. Milestone → Goal → Step, with IDs like `M0.G10.S3`; commit messages carry the ID.
Goal numbers run through a whole milestone across repos, so this repo starts at G6 (G1–G5 were in the notes repo).

## Milestones

| Milestone | Status |
|---|---|
| M0 Foundation | Done (2026-12-19) |
| M1 Basic end-to-end pipeline | Next (no website goals yet) |
| M2–M7 | Planned |

## M0 Foundation — Done (2026-12-19)

**Done when:** `madisyantra.com` shows a site built only from published notes, and it rebuilds by itself whenever the notes repo changes. **Met.**

| Goal | What | Status |
|---|---|---|
| M0.G6 Skeleton | Repo from the Quartz template, branch `main`, title MadisYantra, notes built from an outside folder | Done |
| M0.G7 Export gate | `tools/export_published.py`: only real `publish: true` notes, front-matter allowlist, links to unpublished notes become plain text, counts-only logs; ExplicitPublish on | Done |
| M0.G8 Deploy | `.github/workflows/deploy.yml`: read-only token, private checkout deleted before the build, Pages via GitHub Actions | Done |
| M0.G9 Auto-rebuild | The notes repo starts `deploy.yml` (`workflow_dispatch`) after its check passes on main | Done |
| M0.G10 Home page and five views | Design "Circuit Yantra" v1 | Done |
| M0.G11 Custom domain | `madisyantra.com`: DNS at Spaceship, domain verified, HTTPS enforced, `baseUrl` updated | Done |

### M0.G10 steps

| Step | What | PR |
|---|---|---|
| S1 Tokens | Colours, fonts, dark-only look | |
| S2 Page data | Descriptions, context box, dates from git | |
| S3 Note page | Note layout, chips, code blocks | |
| S4 Gate pages | One page per domain, gate emblems | |
| S5 Home page | Hero, यन्त्र, animated yantra, ways in, latest notes, pipeline | #7 |
| S6 Graph page | Orbit map from the export, Gates page, unlisted generated pages | #8 |
| S7 Checks | Accessibility, overflow, motion, 404 page, analytics off | #9 |

### M0.G11 steps

| Step | What |
|---|---|
| S1 | Verify the domain on the GitHub account (TXT record) |
| S2 | Remove Spaceship's parking records; add apex A/AAAA and `www` CNAME |
| S3 | Set the custom domain in Pages settings |
| S4 | `baseUrl: madisyantra.com` (PR #10) |
| S5 | Enforce HTTPS |

## Later items (not scheduled)

- Tagline (`tagline:` in `tools/site_copy.yaml`).
- Self-host fonts and KaTeX, so the site makes no third-party requests.
- Light mode (v2).
