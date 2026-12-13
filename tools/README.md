# tools

## export_published.py — the publishing gate

The only path from the private `Core_Concepts` notes to this public website
(decision 0004 in `Core_Concepts/_meta/decisions/`).

- Exports only notes with `publish: true` (a real boolean).
- Keeps only safe front-matter fields; `source` and anything unknown are dropped.
- Turns links to unpublished notes into plain text.
- Copies only the attachments that published notes use.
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
