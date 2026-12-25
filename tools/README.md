# tools

## export_published.py — the publishing gate

The only path from the private `Core_Concepts` notes to this public website
(decision 0004 in the private `MadisYantra_System` repo).

- Exports only notes with `publish: true` (a real boolean).
- Keeps only safe front-matter fields; `source` and anything unknown are dropped.
- Turns links to unpublished notes into plain text, and gives links to published notes
  their full path, so a note named like a generated page (`Agentic_AI` and
  `domains/agentic_ai`) is still the one linked to. The link text does not change.
- Turns the note template's opening lines (`Demonstrated in:`, `Roadmap:`, ...) into one
  context box (a `context` callout) on the website; a line that still holds only the
  template's placeholder is dropped. The note in `Core_Concepts` is not changed.
- Copies only the attachments that published notes use.
- Adds `created` and `modified` dates from git history (first and last commit,
  following renames), unless the note sets them itself. The deploy checks out
  `Core_Concepts` with `fetch-depth: 0` for this; with a shallow copy, dates are skipped.
- Gives each published note a `description` (whole sentences from its first paragraph)
  unless the note has one. Search results, link previews and the domain lists use it;
  write `description:` in a note to choose the words yourself.
- Generates the home page (`index.md`), the Graph page (`graph.md`), the Gates page
  (`domains/index.md`) and one page per domain (`domains/<key>.md`) from published notes
  only. Labels come from `Core_Concepts/_meta/note_schema.yaml`; the rest of the wording
  (home sections, gates, descriptions, the "How this site is made" steps) from
  `site_copy.yaml` in this folder. Counts, dates, cards and the map always come from the
  published notes. A note may not live at those paths.
- The Graph page is an orbit map: the centre, one hub per domain at its gate, each
  domain's notes in its quarter, tags beyond them. Lines join a note to its hubs, its tags
  and the published notes it links to (links to unpublished notes draw nothing). The
  same input always gives the same map. Filters and previews are CSS only.
- Generated pages are `unlisted: true`: they are navigation, so Quartz keeps them out of
  search, the sitemap, RSS, backlinks, tag lists and the graph on note pages (which then
  shows notes and tags only). They are still built and linked.
- Art comes from `emblems/` and is styled by `quartz/styles/custom.scss`: `<gate>.svg` for
  each domain page, `yantra.svg` (the home page's yantra) and `yantra_sa.svg` (the word
  यन्त्र, drawn from Tiro Devanagari Sanskrit, SIL Open Font License). If a file is missing
  the page is still made, without it, and the log says so.
- Generated pages are one-line HTML sections (a Markdown HTML block ends at a blank line).
  Their links carry plain repo paths (`domains/<key>`, `graph`, a note's own path), which
  Quartz resolves like any note link. Text from notes is escaped so no HTML or Obsidian
  syntax (`[[links]]`, `%%comments%%`) can form in it.
- Writes to a folder outside both repos, and nothing at all if a problem is found.
- Logs counts only; never names unpublished notes.

Quartz's ExplicitPublish plugin stays on as a second check.

### Local preview (PowerShell)

```powershell
$content = "$env:TEMP\madisyantra_content"
python tools\export_published.py --source ..\Core_Concepts --out $content
npx quartz build --serve -d $content
```

### Tests

```powershell
python -m pip install -r tools\requirements.txt
python -m pytest tools\tests -q
```

Known limit: images written as raw HTML (`<img src=...>`) are not copied; use
Markdown or Obsidian embeds in notes meant for the website.
