# Roadmap: MadisYantra_Web

The website's part of the plan. Milestone → Goal → Step, with IDs like `M0.G10.S3`; commit messages carry the ID.
Goal numbers run through a whole milestone across repos, so this repo starts at G6 (G1–G5 were in the notes repo).
The master plan is `Core_Concepts/roadmap.md`.

**Renumbered on 2026-12-21:** a new M1 was inserted after M0, and the old M1–M7 are now M2–M8. Records written before that date use the old numbers.

## Milestones

| Milestone | Status |
|---|---|
| M0 Foundation | Done (2026-12-21) |
| M1 Knowledge agents and their harness | In progress (G1 design done, decision 0013; expected website work: a preview option in the export) |
| M2 Basic end-to-end pipeline (was M1) | Planned (no website goals yet) |
| M3–M8 | Planned |

## M0 Foundation — Done (2026-12-21)

**Done when:** `madisyantra.com` shows a site built only from published notes, and it rebuilds by itself whenever the notes repo changes. **Met on 2026-12-19.**

| Goal | What | Status |
|---|---|---|
| M0.G6 Skeleton | Repo from the Quartz template, branch `main`, title MadisYantra, notes built from an outside folder | Done |
| M0.G7 Export gate | `tools/export_published.py`: only real `publish: true` notes, front-matter allowlist, links to unpublished notes become plain text, counts-only logs; ExplicitPublish on | Done |
| M0.G8 Deploy | `.github/workflows/deploy.yml`: read-only token, private checkout deleted before the build, Pages via GitHub Actions | Done |
| M0.G9 Auto-rebuild | The notes repo starts `deploy.yml` (`workflow_dispatch`) after its check passes on main | Done |
| M0.G10 Home page and five views | Design "Circuit Yantra" v1 | Done |
| M0.G11 Custom domain | `madisyantra.com`: DNS at Spaceship, domain verified, HTTPS enforced, `baseUrl` updated | Done |
| M0.G12 Notes v2, website part | The export writes the full repo path into every link to a published note, so a link can no longer land on a generated page with the same name (`Agentic_AI` against `domains/agentic_ai`); callouts that hold code keep their text in view on phones; empty folder lists and empty property rows are hidden. Export tests: 69. | Done |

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

## M1 Knowledge agents and their harness — In progress

The milestone's goals and its Done-when test are in `Core_Concepts/roadmap.md`. The agents work in the notes repo; this repo only follows.

Expected website work: M1's Done-when test asks that an agent's pull request pass a trial website build that shows the changed note. The export skips `publish: false` notes today, so it will need a preview option. M1.G1 is settled (decision 0013); this gets its own goal here when M1.G4 needs it.

## Later items (not scheduled)

- Tagline (`tagline:` in `tools/site_copy.yaml`).
- Self-host fonts and KaTeX, so the site makes no third-party requests.
- Light mode (v2).
