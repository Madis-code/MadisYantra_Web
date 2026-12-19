"""Export gate: copy only `publish: true` notes from Core_Concepts into a build folder.

This script is the single place that decides what becomes public (decision 0004).
Quartz then builds the website from the folder it writes.

    python tools/export_published.py --source ../Core_Concepts --out <folder outside this repo>

What it does, in order:
  1. Reads every note in the source repo (files git would commit; nothing ignored).
  2. Keeps only notes whose front-matter says `publish: true` as a real boolean.
  3. Rewrites each published note:
     - front-matter keeps only PUBLIC_FIELDS (default deny: `source` can name a private repo),
     - the first `# Heading` becomes `title` when no title is set,
     - `created` and `modified` come from git history unless the note sets them,
     - the template's opening lines (`Demonstrated in:`, `Roadmap:`, ...) become one context box,
     - links to unpublished notes become plain text, so no dead links or ghost graph nodes.
  4. Copies only the attachments that published notes actually use.
  5. Generates the home page (index.md) and one page per domain (domains/<key>.md),
     built from published notes only. Labels come from the note schema, the rest of the
     wording from tools/site_copy.yaml.
  6. Writes everything only if no problems were found, so the output is never half-done.

Logs show counts only. Names of unpublished notes are never printed, because the
website repo is public and so are its build logs.

Exit codes: 0 = exported, 1 = problems in published notes (nothing written), 2 = refused or setup error.
"""
from __future__ import annotations

import argparse
import os
import posixpath
import re
import shutil
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

import yaml

SITE_ROOT = Path(__file__).resolve().parents[1]
SITE_COPY = SITE_ROOT / "tools" / "site_copy.yaml"
MARKER = ".madisyantra_export"  # marks a folder this script created and may clean
NOTE_SUFFIX = ".md"
SKIP_DIRS = {".git", ".github", ".obsidian", ".vscode", ".venv", "venv", "build", "node_modules", "__pycache__"}

# Front-matter fields allowed onto the public website, in output order.
# Default deny: any other field (e.g. `source`, which can name a private repo) is dropped.
# Add a field here only after deciding it is safe to show the world.
PUBLIC_FIELDS = [
    "title", "aliases", "description", "date", "created", "modified",
    "domain", "type", "status", "tags", "publish",
]

# Pages this script generates. A published note may not use these paths.
HOME_PAGE = "index.md"
DOMAIN_DIR = "domains"
GATES = ("north", "east", "south", "west")
TYPE_ORDER = ["lesson", "concept", "project", "demo", "reference", "decision", "log", "index"]
LATEST_COUNT = 6  # notes listed under "Latest notes" on the home page

# Opening lines of the note template. At the top of a note they become one context box
# (a `context` callout) on the website; the note itself is not changed.
CONTEXT_LABELS = ("Demonstrated in", "System context", "Roadmap", "Builds on",
                  "Read first", "Read before", "Previous", "Next", "See also")
LEAD_LINE = re.compile(r"^(" + "|".join(re.escape(x) for x in CONTEXT_LABELS) + r"):[ \t]*(.*)$")
HTML_COMMENT = re.compile(r"<!--.*?-->")

WIKILINK = re.compile(r"(!?)\[\[([^\[\]\n]+?)\]\]")
MDLINK = re.compile(r"(!?)\[([^\]\n]*)\]\(([^)\s]+)(\s+\"[^\"]*\")?\)")
INLINE_CODE = re.compile(r"(`+)(.+?)\1")
FENCE = re.compile(r"^\s*(```+|~~~+)")
URL_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


class StrictLoader(yaml.SafeLoader):
    """Only true/false are booleans (no YAML 1.1 yes/no/on/off), matching the note check."""


StrictLoader.yaml_implicit_resolvers = {
    first: [(tag, rx) for tag, rx in resolvers if tag != "tag:yaml.org,2002:bool"]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


class Refused(Exception):
    """A safety rule stopped the export before anything was written."""


@dataclass
class NoteInfo:
    """What the generated pages need to know about one published note."""
    rel: str
    title: str
    type: str
    status: str
    domains: list[str]
    lesson: int | None
    modified: str | None


@dataclass
class Result:
    scanned: int = 0
    published: int = 0
    unpublished: int = 0
    invalid: int = 0
    assets: int = 0
    unwrapped: int = 0
    generated: int = 0  # home page + domain pages
    dated: int = 0  # published notes that got dates from git
    dates_note: str = ""  # why git dates were skipped, if they were
    warnings: list[str] = field(default_factory=list)  # never about unpublished notes
    problems: list[str] = field(default_factory=list)  # only ever about published notes
    files: dict[str, str] = field(default_factory=dict)  # out path -> page text
    copies: dict[str, str] = field(default_factory=dict)  # out path -> source path


# ------------------------------------------------------------------ reading the source
def candidate_files(root: Path) -> list[str]:
    """Files a commit would contain: tracked plus new files not ignored by .gitignore."""
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True, check=True,
        ).stdout.decode("utf-8")
        paths = [p for p in out.split("\0") if p]
    except (OSError, subprocess.CalledProcessError):
        paths = [(Path(d) / f).relative_to(root).as_posix() for d, _, fs in os.walk(root) for f in fs]
    keep = []
    for p in paths:
        parts = p.split("/")
        if any(x in SKIP_DIRS or x.startswith(".") for x in parts):
            continue
        if (root / p).is_file():
            keep.append(p)
    return sorted(set(keep))


def split_front_matter(text: str) -> tuple[dict | None, str]:
    """Return (front-matter dict, body). (None, text) if missing or invalid."""
    lines = text.lstrip("\ufeff").replace("\r\n", "\n").split("\n")
    if lines[0].rstrip() != "---":
        return None, "\n".join(lines)
    for i in range(1, len(lines)):
        if lines[i].rstrip() == "---":
            try:
                fm = yaml.load("\n".join(lines[1:i]), Loader=StrictLoader)
            except yaml.YAMLError:
                return None, "\n".join(lines)
            if not isinstance(fm, dict):
                return None, "\n".join(lines)
            return fm, "\n".join(lines[i + 1:])
    return None, "\n".join(lines)


def load_domain_labels(source: Path) -> dict[str, str]:
    """Domain key -> label, in schema order, from Core_Concepts/_meta/note_schema.yaml."""
    data = yaml.load((source / "_meta" / "note_schema.yaml").read_text(encoding="utf-8"), Loader=StrictLoader)
    values = (((data or {}).get("fields") or {}).get("domain") or {}).get("values") or {}
    if not isinstance(values, dict):
        return {}
    return {str(k): str(v) for k, v in values.items()}


def load_site_copy(path: Path) -> dict:
    """The wording for generated pages. Refused if the file is malformed."""
    if not path.is_file():
        raise Refused(f"site copy {path} not found")
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=StrictLoader) or {}
    home = data.get("home") or {}
    domains = data.get("domains") or {}
    if not isinstance(home, dict) or not isinstance(domains, dict):
        raise Refused(f"{path}: expected `home:` and `domains:` sections")
    copy = {"home": {"title": str(home.get("title") or "Home"), "lead": str(home.get("lead") or "").strip()},
            "domains": {}}
    gates_used: list[str] = []
    for key, entry in domains.items():
        if not isinstance(entry, dict):
            raise Refused(f"{path}: the entry for {key} must have `gate` and `description`")
        gate = entry.get("gate")
        if gate is not None:
            if gate not in GATES:
                raise Refused(f"{path}: gate for {key} must be one of {', '.join(GATES)}")
            gates_used.append(gate)
        copy["domains"][str(key)] = {"gate": gate, "description": str(entry.get("description") or "").strip()}
    if len(gates_used) != len(set(gates_used)):
        raise Refused(f"{path}: two domains share a gate")
    return copy


# ------------------------------------------------------------------ dates from git
def git(root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return done.stdout.decode("utf-8").strip()


def git_dates(root: Path, rels: list[str]) -> tuple[dict[str, dict[str, str]], str]:
    """Created (first commit, following renames) and modified (last commit) dates.

    Returns (dates per note, why dates were skipped or ""). Only commit dates are read;
    nothing else from the history.
    """
    if git(root, "rev-parse", "--is-inside-work-tree") != "true":
        return {}, "the source is not a git checkout"
    if git(root, "rev-parse", "--is-shallow-repository") == "true":
        return {}, "the source history is shallow; check it out with fetch-depth: 0"
    dates: dict[str, dict[str, str]] = {}
    for rel in rels:
        found: dict[str, str] = {}
        added = git(root, "log", "--follow", "--diff-filter=A", "--format=%aI", "--", rel)
        if added:
            found["created"] = added.splitlines()[-1].strip()
        last = git(root, "log", "-1", "--format=%aI", "--", rel)
        if last:
            found["modified"] = last.strip()
        if found:
            dates[rel] = found
    return dates, ""


def as_datetime(value) -> datetime | None:
    """Parse a date or timestamp; a value without a time zone is read as UTC."""
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def context_box(body: str) -> str:
    """Turn the note's opening `Label: value` lines into one `context` callout.

    Only labels from CONTEXT_LABELS count, and only as a block at the very top that ends
    at a blank line or a heading. A line that still holds the template's placeholder
    (an HTML comment, nothing else) is dropped. Anything else is left exactly as written.
    """
    lines = body.split("\n")
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1
    end, found = start, []
    while end < len(lines) and (m := LEAD_LINE.match(lines[end].strip())):
        found.append(m)
        end += 1
    if not found:
        return body
    if end < len(lines) and lines[end].strip() and not lines[end].lstrip().startswith("#"):
        return body  # the paragraph goes on with ordinary text: not a context block
    box: list[str] = []
    for m in found:
        value = HTML_COMMENT.sub("", m.group(2)).strip()
        if value:
            box += [">"] if box else ["> [!context]"]
            box.append(f"> **{m.group(1)}:** {value}")
    if box:
        box.append("")
    return "\n".join(lines[:start] + box + lines[end:])


# ------------------------------------------------------------------ link handling
class Linker:
    def __init__(self, published: list[str], assets: list[str]):
        self.published = set(published)
        self.by_stem: dict[str, list[str]] = {}
        for rel in published:
            self.by_stem.setdefault(Path(rel).stem.lower(), []).append(rel)
        self.all_assets = set(assets)
        self.assets_by_name: dict[str, list[str]] = {}
        for rel in assets:
            self.assets_by_name.setdefault(Path(rel).name.lower(), []).append(rel)

    def note_is_published(self, target: str) -> bool:
        name = target[:-3] if target.lower().endswith(NOTE_SUFFIX) else target
        if "/" in name:
            want = name.lower().lstrip("/") + NOTE_SUFFIX
            return any(rel.lower() == want or rel.lower().endswith("/" + want) for rel in self.published)
        return name.lower() in self.by_stem

    def find_asset(self, target: str, note_rel: str) -> tuple[str | None, str]:
        """Resolve an Obsidian-style attachment name. Returns (rel path, error)."""
        if "/" in target:
            rel = posixpath.normpath(target.lstrip("/"))
            return (rel, "") if rel in self.all_assets else (None, "not found")
        here = posixpath.dirname(note_rel)
        for rel in (posixpath.join(here, target) if here else target, f"_attachments/{target}"):
            if rel in self.all_assets:
                return rel, ""
        matches = self.assets_by_name.get(target.lower(), [])
        if len(matches) == 1:
            return matches[0], ""
        return None, "not found" if not matches else "ambiguous name, use a path"


def is_asset_target(target: str) -> bool:
    suffix = Path(target).suffix.lower()
    return bool(suffix) and suffix != NOTE_SUFFIX


def mask_inline_code(text: str) -> tuple[str, list[str]]:
    spans: list[str] = []

    def keep(m: re.Match) -> str:
        spans.append(m.group(0))
        return f"\x00{len(spans) - 1}\x00"

    return INLINE_CODE.sub(keep, text), spans


def unmask(text: str, spans: list[str]) -> str:
    return re.sub(r"\x00(\d+)\x00", lambda m: spans[int(m.group(1))], text)


def rewrite_links(text: str, note_rel: str, linker: Linker, res: Result, used_assets: set[str]) -> str:
    def wikilink(m: re.Match) -> str:
        embed, inner = m.group(1), m.group(2).replace("\\|", "|")
        target, _, alias = inner.partition("|")
        target_path, _, _heading = target.strip().partition("#")
        target_path = target_path.strip()
        if not target_path:  # [[#heading]] inside the same note
            return m.group(0)
        if is_asset_target(target_path):
            rel, err = linker.find_asset(target_path, note_rel)
            if rel is None:
                res.problems.append(f"{note_rel}: attachment '{target_path}' {err}")
                return m.group(0)
            used_assets.add(rel)
            return m.group(0)
        if linker.note_is_published(target_path):
            return m.group(0)
        res.unwrapped += 1
        if embed:
            return ""  # an embedded unpublished note: drop it
        return alias.strip() or target_path.split("/")[-1]

    def mdlink(m: re.Match) -> str:
        embed, label, url = m.group(1), m.group(2), m.group(3)
        if URL_SCHEME.match(url) or url.startswith("#"):
            return m.group(0)
        path = unquote(url.split("#", 1)[0])
        rel = posixpath.normpath(posixpath.join(posixpath.dirname(note_rel), path))
        if rel.startswith("../") or rel == "..":
            res.problems.append(f"{note_rel}: link '{url}' points outside the notes repo")
            return m.group(0)
        if rel.lower().endswith(NOTE_SUFFIX):
            if rel in linker.published:
                return m.group(0)
            res.unwrapped += 1
            return "" if embed else label
        if rel not in linker.all_assets:
            res.problems.append(f"{note_rel}: attachment '{url}' not found")
            return m.group(0)
        used_assets.add(rel)
        return m.group(0)

    out_lines: list[str] = []
    in_fence: str | None = None
    for line in text.split("\n"):
        fence = FENCE.match(line)
        if in_fence:
            out_lines.append(line)
            if fence and fence.group(1)[0] == in_fence[0] and len(fence.group(1)) >= len(in_fence):
                in_fence = None
            continue
        if fence:
            in_fence = fence.group(1)
            out_lines.append(line)
            continue
        masked, spans = mask_inline_code(line)
        masked = WIKILINK.sub(wikilink, masked)
        masked = MDLINK.sub(mdlink, masked)
        out_lines.append(unmask(masked, spans))
    return "\n".join(out_lines)


# ------------------------------------------------------------------ note rewriting
def public_front_matter(fm: dict, body: str) -> tuple[dict, str]:
    out = {k: fm[k] for k in PUBLIC_FIELDS if k in fm}
    if "title" not in out:
        lines = body.split("\n")
        first = next((i for i, l in enumerate(lines) if l.strip()), None)
        if first is not None and lines[first].startswith("# "):
            out = {"title": lines[first][2:].strip(), **out}
            body = "\n".join(lines[:first] + lines[first + 1:]).lstrip("\n")
    return out, body


class FrontMatterDumper(yaml.SafeDumper):
    """One field per line, lists inline (`domain: [agentic_ai]`, as Obsidian writes them)."""


FrontMatterDumper.add_representer(
    list, lambda d, v: d.represent_sequence("tag:yaml.org,2002:seq", v, flow_style=True))
FrontMatterDumper.add_representer(
    dict, lambda d, v: d.represent_mapping("tag:yaml.org,2002:map", v, flow_style=False))


def render(fm: dict, body: str) -> str:
    head = yaml.dump(fm, Dumper=FrontMatterDumper, sort_keys=False, allow_unicode=True, width=10_000).strip()
    return f"---\n{head}\n---\n\n{body.rstrip()}\n"


# ------------------------------------------------------------------ generated pages
def page_link(rel: str, label: str) -> str:
    target = rel[:-len(NOTE_SUFFIX)] if rel.endswith(NOTE_SUFFIX) else rel
    label = label.replace("|", "/").replace("[", "(").replace("]", ")")
    return f"[[{target}|{label}]]"


def reading_order(n: NoteInfo) -> tuple:
    """Lessons first, in lesson order; then everything else by title."""
    lesson = n.lesson if n.type == "lesson" and isinstance(n.lesson, int) else 10**6
    return (0 if n.type == "lesson" else 1, lesson, n.title.casefold())


def newest_first(notes: list[NoteInfo]) -> list[NoteInfo]:
    """Most recently modified first; by title when any note has no date."""
    by_title = sorted(notes, key=lambda n: n.title.casefold())
    if notes and all(as_datetime(n.modified) for n in notes):
        return sorted(by_title, key=lambda n: as_datetime(n.modified), reverse=True)
    return by_title


def human_list(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else ""


def domain_pages(labels: dict[str, str], copy: dict, notes: list[NoteInfo], res: Result) -> None:
    for key, label in labels.items():
        entry = copy["domains"].get(key)
        if entry is None:
            res.warnings.append(f"no wording for domain '{key}' in tools/site_copy.yaml; its page has no gate")
            entry = {"gate": None, "description": ""}
        members = sorted((n for n in notes if key in n.domains), key=reading_order)
        counts = Counter(n.type for n in members)
        fm: dict = {
            "title": label,
            "description": entry["description"] or f"Notes on {label}.",
            "type": "index",
            "domain": [key],
        }
        if entry["gate"]:
            fm["gate"] = entry["gate"]
        fm["note_count"] = len(members)
        fm["type_counts"] = {t: counts[t] for t in sorted(counts, key=lambda t: (
            TYPE_ORDER.index(t) if t in TYPE_ORDER else len(TYPE_ORDER), t))}
        stamps = [d for d in (as_datetime(n.modified) for n in members) if d]
        if stamps:
            fm["modified"] = max(stamps).isoformat()
        fm["publish"] = True

        lines = [entry["description"], "", "## Notes", ""] if entry["description"] else ["## Notes", ""]
        if members:
            for i, n in enumerate(members, 1):
                lines.append(f"{i}. {page_link(n.rel, n.title)}: {n.type.capitalize()} · {n.status.capitalize()}")
        else:
            lines.append("First notes soon.")
        res.files[f"{DOMAIN_DIR}/{key}{NOTE_SUFFIX}"] = render(fm, "\n".join(lines))
        res.generated += 1


def home_page(labels: dict[str, str], copy: dict, notes: list[NoteInfo], res: Result) -> None:
    lead = copy["home"]["lead"]
    about = f"notes on {human_list(list(labels.values()))}" if labels else "notes"
    description = f"{lead}: {about}." if lead else f"{about[0].upper()}{about[1:]}."
    fm = {
        "title": copy["home"]["title"],
        "description": description,
        "type": "index",
        "note_count": len(notes),
        "domain_count": len(labels),
        "publish": True,
    }
    lines = [description, ""]
    if labels:
        lines += ["## The four gates" if len(labels) == 4 else "## Domains", ""]
        for key, label in labels.items():
            count = sum(1 for n in notes if key in n.domains)
            status = f"{count} note{'s' if count != 1 else ''}" if count else "first notes soon"
            lines.append(f"- {page_link(f'{DOMAIN_DIR}/{key}{NOTE_SUFFIX}', label)}: {status}")
        lines.append("")
    lines += ["## Latest notes", ""]
    latest = newest_first(notes)[:LATEST_COUNT]
    lines += [f"- {page_link(n.rel, n.title)}" for n in latest] or ["First notes soon."]
    res.files[HOME_PAGE] = render(fm, "\n".join(lines))
    res.generated += 1


def reserved(rel: str) -> bool:
    low = rel.lower()
    return low == HOME_PAGE or low.startswith(DOMAIN_DIR + "/")


# ------------------------------------------------------------------ the export
def plan_export(source: Path, copy: dict | None = None) -> Result:
    res = Result()
    files = candidate_files(source)
    notes = [f for f in files if f.endswith(NOTE_SUFFIX)]
    assets = [f for f in files if not f.endswith(NOTE_SUFFIX)]

    parsed: dict[str, tuple[dict, str]] = {}
    for rel in notes:
        res.scanned += 1
        fm, body = split_front_matter((source / rel).read_text(encoding="utf-8"))
        if fm is None:
            res.invalid += 1
        elif fm.get("publish") is True:
            parsed[rel] = (fm, body)
        else:
            res.unpublished += 1
    res.published = len(parsed)

    for rel in parsed:
        if reserved(rel):
            res.problems.append(f"{rel}: this path is reserved for a page the export generates; move the note")

    dates, res.dates_note = git_dates(source, list(parsed)) if parsed else ({}, "")
    res.dated = len(dates)

    linker = Linker(list(parsed), assets)
    used_assets: set[str] = set()
    infos: list[NoteInfo] = []
    for rel, (fm, body) in parsed.items():
        fm_out, body = public_front_matter(fm, body)
        for key, value in dates.get(rel, {}).items():
            fm_out.setdefault(key, value)  # a date written in the note wins
        fm_out = {k: fm_out[k] for k in PUBLIC_FIELDS if k in fm_out}
        body = rewrite_links(context_box(body), rel, linker, res, used_assets)
        res.files[rel] = render(fm_out, body)
        domains = fm_out.get("domain") or []
        infos.append(NoteInfo(
            rel=rel,
            title=str(fm_out.get("title") or Path(rel).stem),
            type=str(fm_out.get("type") or "note"),
            status=str(fm_out.get("status") or ""),
            domains=[str(d) for d in domains] if isinstance(domains, list) else [],
            lesson=fm.get("lesson") if isinstance(fm.get("lesson"), int) else None,  # used for order only
            modified=str(fm_out["modified"]) if "modified" in fm_out else None,
        ))
    for rel in sorted(used_assets):
        res.copies[rel] = str(source / rel)
    res.assets = len(used_assets)

    if copy is not None:
        labels = load_domain_labels(source)
        domain_pages(labels, copy, infos, res)
        home_page(labels, copy, infos, res)
    return res


def check_out_dir(out: Path, protected: list[Path]) -> None:
    if len(out.parts) < 3:
        raise Refused(f"--out {out} is too close to a drive root; use a dedicated folder")
    for root in protected:
        if out == root or root in out.parents:
            raise Refused(f"--out must be outside {root}")
        if out in root.parents:
            raise Refused(f"--out must not contain {root}")
    if out.exists() and any(out.iterdir()) and not (out / MARKER).exists():
        raise Refused(f"--out {out} is not empty and was not created by this script; empty it or pick another folder")


def write_export(res: Result, out: Path) -> None:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    (out / MARKER).write_text("Created by tools/export_published.py; safe to delete.\n", encoding="utf-8")
    for rel, text in res.files.items():
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text, encoding="utf-8", newline="\n")
    for rel, src in res.copies.items():
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Export only published notes for the website build.")
    ap.add_argument("--source", type=Path, required=True, help="path to the Core_Concepts checkout")
    ap.add_argument("--out", type=Path, required=True, help="build folder, outside both repos")
    ap.add_argument("--site-copy", type=Path, default=SITE_COPY, help="wording for generated pages")
    ap.add_argument("--list", action="store_true", help="also list the published notes (never unpublished ones)")
    args = ap.parse_args(argv)
    source, out = args.source.resolve(), args.out.resolve()

    if not (source / "_meta" / "note_schema.yaml").is_file():
        print(f"setup problem: {source} does not look like Core_Concepts (no _meta/note_schema.yaml)", file=sys.stderr)
        return 2
    try:
        check_out_dir(out, [SITE_ROOT, source])
        copy = load_site_copy(args.site_copy)
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2

    res = plan_export(source, copy)
    dates = f"Dates from git for {res.dated} of {res.published} published notes"
    summary = (
        f"Scanned {res.scanned} notes: {res.published} published, {res.unpublished} not published, "
        f"{res.invalid} without valid front-matter. {res.assets} attachments, "
        f"{res.unwrapped} links to unpublished notes turned into plain text. "
        f"Generated {res.generated} pages (home and domains). "
        f"{dates}{' (' + res.dates_note + ')' if res.dates_note else ''}."
    )
    for w in res.warnings:
        print(f"warning: {w}")
    if res.problems:
        for p in res.problems:
            print(f"problem: {p}")
        print(summary)
        print(f"Nothing written: fix the {len(res.problems)} problems above in Core_Concepts.")
        return 1
    write_export(res, out)
    if args.list:
        for rel in sorted(res.files):
            print(f"published: {rel}")
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
