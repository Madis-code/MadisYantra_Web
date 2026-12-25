# How to use this repo

Maintenance guide for [madisyantra.com](https://madisyantra.com). The plan is kept in a separate private repo; the export, the generated pages, local preview and tests are in [tools/README.md](tools/README.md).

## What lives here, and what does not

- Here: Quartz, the site's look, the export gate, the deploy workflow.
- Not here: notes. They come from the private notes repo at build time, are exported to a folder outside this repo, and are never committed. `content/` and `_core_concepts/` stay in `.gitignore` as guards.

## Common changes

| To change | Edit |
|---|---|
| Home, Graph and Gates wording, tagline | `tools/site_copy.yaml` |
| Colours, fonts, site title, `baseUrl` | `quartz.config.yaml` |
| Everything else in the look | `quartz/styles/custom.scss` (one section per G10 step) |
| Gate emblems, yantra art | `tools/emblems/` |
| What a note page shows | the note itself, in the notes repo |

After a change: preview locally (commands in `tools/README.md`), run the tests, then commit on `main` with exact paths and push.

## Deploy

- **Deploy site** (`.github/workflows/deploy.yml`) runs on every push to `main`, and when the notes repo's check passes on its `main`.
- Watch it: `gh run list --repo Madis-code/MadisYantra_Web`. The export step's log shows counts only, never note names.
- A failed deploy leaves the previous site live. Fix, push again.

## Domain and HTTPS

- `madisyantra.com` at Spaceship. Apex: four A + four AAAA records to GitHub Pages; `www`: CNAME `madis-code.github.io`. The `_github-pages-challenge-Madis-code` TXT record must stay.
- GitHub's view of the DNS: `gh api repos/Madis-code/MadisYantra_Web/pages/health`.
- `baseUrl` in `quartz.config.yaml` is the only place the address is written.

## Upgrading Quartz

`npx quartz upgrade` pulls from upstream. Local edits to Quartz's own files can conflict; so far only `README.md`, `quartz.config.yaml` and `quartz/styles/custom.scss` are ours. Never open PRs against jackyzha0/quartz. Do not run `npm audit fix` or commit a rewritten `package-lock.json`.

## Rules for this public repo

- Nothing from the notes repo is ever committed here.
- Logs show counts only.
- Tokens are minimal, one repo each, expiring December 2027.
- The deploy never runs on pull requests; `pull_request_target` is never used.
