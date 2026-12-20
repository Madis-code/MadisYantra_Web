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
     - `description` comes from the first paragraph when the note has none (search, previews, lists),
     - links to unpublished notes become plain text, so no dead links or ghost graph nodes.
  4. Copies only the attachments that published notes actually use.
  5. Generates the home page (index.md), the Graph page (graph.md), the Gates page
     (domains/index.md) and one page per domain (domains/<key>.md), built from published
     notes only. Labels come from the note schema, the rest of the wording from
     tools/site_copy.yaml, the art from tools/emblems/ (<gate>.svg for each domain,
     yantra.svg and yantra_sa.svg for the home page). Generated pages are navigation, not
     knowledge: they are unlisted (kept out of search, the sitemap, backlinks and the graph).
  6. Writes everything only if no problems were found, so the output is never half-done.

Logs show counts only. Names of unpublished notes are never printed, because the
website repo is public and so are its build logs.

Exit codes: 0 = exported, 1 = problems in published notes (nothing written), 2 = refused or setup error.
"""
from __future__ import annotations

import argparse
import math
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
EMBLEMS = SITE_ROOT / "tools" / "emblems"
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
GRAPH_PAGE = "graph.md"
DOMAIN_DIR = "domains"
GATES_PAGE = f"{DOMAIN_DIR}/index.md"
HOME_ART, WORD_ART = "yantra.svg", "yantra_sa.svg"  # in the emblems folder
GATES = ("north", "east", "south", "west")
TYPE_ORDER = ["lesson", "concept", "project", "demo", "reference", "decision", "log", "index"]
LATEST_COUNT = 6  # notes listed under "Latest notes" on the home page
DESCRIPTION_WANT, DESCRIPTION_LIMIT = 90, 220  # characters: whole sentences until WANT, cut at LIMIT
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")
MARKDOWN_SPECIAL = re.compile(r"([\\`*_\[\]<>#$|~=%])")  # % too: %%comments%% must not form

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
    description: str = ""
    tags: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)  # published notes this note links to (repo paths)


@dataclass
class Result:
    scanned: int = 0
    published: int = 0
    unpublished: int = 0
    invalid: int = 0
    assets: int = 0
    unwrapped: int = 0
    generated: int = 0  # home, graph and gates pages + domain pages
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
    graph = data.get("graph") or {}
    gates = data.get("gates") or {}
    if not all(isinstance(x, dict) for x in (home, domains, graph, gates)):
        raise Refused(f"{path}: expected `home:`, `domains:`, `graph:` and `gates:` sections")

    def text(part: dict, key: str, where: str) -> str:
        value = part.get(key)
        if value is None:
            return ""
        if isinstance(value, (dict, list, bool)):
            raise Refused(f"{path}: {where}.{key} must be text")
        return " ".join(str(value).split())

    def section(key: str, fields: tuple[str, ...]) -> dict:
        part = home.get(key) or {}
        if not isinstance(part, dict):
            raise Refused(f"{path}: home.{key} must have {', '.join(fields)}")
        return {f: text(part, f, f"home.{key}") for f in fields}

    pipeline = home.get("pipeline") or {}
    if not isinstance(pipeline, dict) or not isinstance(pipeline.get("steps") or [], list):
        raise Refused(f"{path}: home.pipeline needs eyebrow, title, lead and a list of steps")
    steps = []
    for i, step in enumerate(pipeline.get("steps") or [], 1):
        if not isinstance(step, dict):
            raise Refused(f"{path}: home.pipeline step {i} must have name, title and text")
        steps.append({f: text(step, f, f"home.pipeline step {i}") for f in ("name", "title", "text")}
                     | {"gate": step.get("gate") is True})
    copy = {
        "home": {
            "title": text(home, "title", "home") or "Home",
            **{f: text(home, f, "home") for f in ("lead", "word", "gloss", "tagline")},
            "ways": section("ways", ("eyebrow", "title", "lead")),
            "latest": section("latest", ("eyebrow", "title")),
            "pipeline": section("pipeline", ("eyebrow", "title", "lead")) | {"steps": steps},
        },
        "graph": {f: text(graph, f, "graph") for f in ("title", "description", "card", "lead", "list")},
        "gates": {f: text(gates, f, "gates") for f in ("title", "description")},
        "domains": {},
    }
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


def plain_text(md: str) -> str:
    """One paragraph of Markdown as plain text: links become their text, emphasis marks go."""
    def wiki(m: re.Match) -> str:
        if m.group(1):
            return ""  # an embed has no text
        target, _, alias = m.group(2).partition("|")
        return alias.strip() or target.split("#")[0].strip().split("/")[-1]

    t = WIKILINK.sub(wiki, md)
    t = MDLINK.sub(lambda m: "" if m.group(1) else m.group(2), t)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"(\*\*|__)(.+?)\1", r"\2", t)
    t = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"\1", t)
    t = re.sub(r"(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)", r"\1", t)
    t = re.sub(r"==(.+?)==", r"\1", t)
    t = re.sub(r"<[^>]+>", "", t)
    return re.sub(r"\s+", " ", t).strip()


def first_paragraph(body: str) -> str:
    """The first paragraph of prose: no heading, callout, list, table, code, embed or HTML."""
    para: list[str] = []
    in_fence: str | None = None
    skipping = False
    for line in body.split("\n"):
        stripped = line.strip()
        fence = FENCE.match(line)
        if in_fence:
            if fence and fence.group(1)[0] == in_fence[0] and len(fence.group(1)) >= len(in_fence):
                in_fence = None
            continue
        if fence:
            if para:
                break
            in_fence = fence.group(1)
            continue
        if not stripped:
            if para:
                break
            skipping = False
            continue
        if para:
            para.append(stripped)
            continue
        if skipping or stripped.startswith(("#", ">", "- ", "* ", "+ ", "|", "<", "!", "[^", "$$", "---", "***")) \
                or re.match(r"\d+[.)]\s", stripped) or LEAD_LINE.match(stripped):
            skipping = True
            continue
        para.append(stripped)
    return " ".join(para)


def derive_description(body: str) -> str:
    """Whole sentences from the first paragraph: at least DESCRIPTION_WANT characters if the
    paragraph has them, cut at a word near DESCRIPTION_LIMIT."""
    text = plain_text(first_paragraph(body))
    out = ""
    for sentence in SENTENCE_END.split(text):
        out = f"{out} {sentence}".strip()
        if len(out) >= DESCRIPTION_WANT:
            break
    if len(out) > DESCRIPTION_LIMIT:
        out = out[:DESCRIPTION_LIMIT].rsplit(" ", 1)[0].rstrip(",;:—-") + "…"
    return out


def md_text(text: str) -> str:
    """Plain text made safe inside Markdown (no accidental links, tags, maths or HTML)."""
    return MARKDOWN_SPECIAL.sub(r"\\\1", text)


HTML_ESCAPES = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "[": "&#91;", "]": "&#93;", "%": "&#37;"}


def html_text(text: str) -> str:
    """Plain text made safe inside the one-line HTML of generated pages.

    Whitespace collapses to single spaces. Besides HTML's own characters, [ ] and % become
    character references, so Obsidian syntax ([[links]], %%comments%%) can never form."""
    return "".join(HTML_ESCAPES.get(c, c) for c in " ".join(str(text).split()))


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

    def resolve_note(self, target: str) -> str | None:
        """The published note a link points to; None when there is none or the name is ambiguous."""
        name = target[:-3] if target.lower().endswith(NOTE_SUFFIX) else target
        if "/" in name:
            want = name.lower().lstrip("/") + NOTE_SUFFIX
            found = sorted(rel for rel in self.published if rel.lower() == want)
            found = found or sorted(rel for rel in self.published if rel.lower().endswith("/" + want))
        else:
            found = self.by_stem.get(name.lower(), [])
        return found[0] if len(found) == 1 else None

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


def rewrite_links(text: str, note_rel: str, linker: Linker, res: Result, used_assets: set[str],
                  links: set[str] | None = None) -> str:
    """Links to unpublished notes become plain text; links to published notes get their full path.
    `links` collects the published notes linked to."""
    in_table = [False]   # set per line: inside a table row the alias bar must stay escaped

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
            hit = linker.resolve_note(target_path)
            if not hit:
                return m.group(0)
            if links is not None:
                links.add(hit)
            # Write the full path so Quartz cannot pick a generated page of the same name
            # (Agentic_AI.md and domains/agentic_ai.md); the label stays what the reader saw.
            heading = f"#{_heading.strip()}" if _heading.strip() else ""
            label = alias.strip() or target.strip()
            sep = "\\|" if in_table[0] else "|"
            return f"{embed}[[{hit[:-len(NOTE_SUFFIX)]}{heading}{sep}{label}]]"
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
                if links is not None:
                    links.add(rel)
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
        in_table[0] = line.lstrip().startswith("|")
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
    label = re.sub(r"%(?=%)", "%\u2060", label)  # a word joiner between % signs: no %%comment%% can form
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


def plural(type_: str) -> str:
    return {"index": "Indexes"}.get(type_, type_.capitalize() + "s")


def type_order(t: str) -> tuple:
    return (TYPE_ORDER.index(t) if t in TYPE_ORDER else len(TYPE_ORDER), t)


def gate_hero(entry: dict, description: str, members: list[NoteInfo], emblem: str) -> str:
    """The card at the top of a domain page: gate, description, counts and the emblem.

    One line of HTML (a Markdown HTML block ends at the first blank line)."""
    counts = Counter(n.type for n in members)
    stats = [("Notes", len(members))] + [(plural(t), counts[t]) for t in sorted(counts, key=type_order)]
    stat_html = "".join(f"<span>{html_text(name)} <b>{count:03d}</b></span>" for name, count in stats)
    gate = entry["gate"]
    label = f"{gate.capitalize()} gate" if gate else "Domain"
    parts = [
        f'<div class="my-gate" data-gate="{html_text(gate or "none")}">',
        '<div class="my-gate-text">',
        f'<p class="my-gate-label">{html_text(label)}</p>',
        f'<p class="my-gate-lead">{html_text(description)}</p>',
        f'<p class="my-gate-stats">{stat_html}</p>',
        "</div>",
        f'<div class="my-gate-emblem">{emblem}</div>' if emblem else "",
        "</div>",
    ]
    return "".join(parts)


def note_row(i: int, n: NoteInfo) -> list[str]:
    """One numbered entry: title, then `Type · Status · #tags`, then the description.

    A loose list (blank lines between parts), so each part is its own paragraph to style."""
    pad = " " * len(f"{i}. ")
    meta = " · ".join(x for x in (n.type.capitalize(), n.status.capitalize()) if x)
    tags = " ".join(f"#{t}" for t in n.tags)
    lines = [f"{i}. {page_link(n.rel, n.title)}", "", f"{pad}{md_text(meta)}{' · ' + tags if tags else ''}"]
    if n.description:
        lines += ["", f"{pad}{md_text(n.description)}"]
    return lines + [""]


def domain_pages(labels: dict[str, str], copy: dict, notes: list[NoteInfo], res: Result,
                 emblems: Path | None = None) -> None:
    for key, label in labels.items():
        entry = copy["domains"].get(key)
        if entry is None:
            res.warnings.append(f"no wording for domain '{key}' in tools/site_copy.yaml; its page has no gate")
            entry = {"gate": None, "description": ""}
        members = sorted((n for n in notes if key in n.domains), key=reading_order)
        counts = Counter(n.type for n in members)
        description = entry["description"] or f"Notes on {label}."
        fm: dict = {
            "title": label,
            "description": description,
            "type": "index",
            "domain": [key],
        }
        if entry["gate"]:
            fm["gate"] = entry["gate"]
        fm["note_count"] = len(members)
        fm["type_counts"] = {t: counts[t] for t in sorted(counts, key=type_order)}
        stamps = [d for d in (as_datetime(n.modified) for n in members) if d]
        if stamps:
            fm["modified"] = max(stamps).isoformat()
        generated_flags(fm)

        emblem = ""
        if entry["gate"] and emblems is not None:
            emblem = read_art(emblems, f"{entry['gate']}.svg")
            if emblem is None:
                res.warnings.append(f"no emblem {entry['gate']}.svg in {emblems}; the {label} page has none")
                emblem = ""

        lines = [gate_hero(entry, description, members, emblem), ""]
        tag_counts = Counter(t for n in members for t in n.tags)
        if tag_counts:
            lines += [" ".join(f"#{t}" for t, _ in sorted(tag_counts.items(), key=lambda x: (-x[1], x[0]))), ""]
        lines += ["## Notes", ""]
        if members:
            for i, n in enumerate(members, 1):
                lines += note_row(i, n)
        else:
            lines += ["First notes soon.", ""]
        others = [(k, l) for k, l in labels.items() if k != key]
        if others:
            lines += ["## Other gates", ""]
            for k, l in others:
                count = sum(1 for n in notes if k in n.domains)
                status = f"{count} note{'s' if count != 1 else ''}" if count else "First notes soon"
                gate = (copy["domains"].get(k) or {}).get("gate")
                where = f"{gate.capitalize()} gate · {status}" if gate else status
                lines += [f"- {page_link(f'{DOMAIN_DIR}/{k}{NOTE_SUFFIX}', l)}", "", f"  {md_text(where)}", ""]
        res.files[f"{DOMAIN_DIR}/{key}{NOTE_SUFFIX}"] = render(fm, "\n".join(lines))
        res.generated += 1


def generated_flags(fm: dict) -> dict:
    """Every generated page: no properties chips, unlisted, published.

    Unlisted (Quartz's unlisted-pages plugin) keeps navigation pages out of the search index,
    the sitemap, RSS, backlinks, tag lists and the graph: those are for notes. The pages are
    still built and linked. It also keeps their inline art out of contentIndex.json."""
    fm["quartz-properties"] = False
    fm["unlisted"] = True
    fm["publish"] = True
    return fm


def read_art(folder: Path, name: str) -> str | None:
    """An SVG from the emblems folder on one line (for a Markdown HTML block), or None if missing."""
    svg = folder / name
    return " ".join(svg.read_text(encoding="utf-8").split()) if svg.is_file() else None


# ------------------------------------------------------------------ the home page (M0.G10.S5)
# Four sections, each one line of HTML (a Markdown HTML block ends at the first blank line).
# Links carry plain repo paths (domains/<key>, graph, a note's own path): Quartz resolves them
# like any note link. data-no-popover keeps hover previews off the big cards.
ARROW = ('<svg class="my-arrow" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" '
         'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
         '<path d="M5 12h14M13 6l6 6-6 6"/></svg>')


def notes_text(count: int) -> str:
    return f"{count:03d} note{'s' if count != 1 else ''}"


def home_link(href: str, inner: str, cls: str, gate: str = "") -> str:
    data = f' data-gate="{html_text(gate)}"' if gate else ""
    return f'<a class="{cls}"{data} href="{html_text(href)}" data-no-popover="true">{inner}</a>'


def wordmark(title: str) -> str:
    """The name on two lines, split before its last capital letter: MadisYantra -> Madis / Yantra."""
    cut = max((i for i, c in enumerate(title) if c.isupper() and i > 0), default=0)
    parts = [title[:cut], title[cut:]] if cut else [title]
    return "".join(f"<span>{html_text(p)}</span>" for p in parts if p.strip())


def section_head(part: dict, level: int = 2) -> str:
    out = []
    if part.get("eyebrow"):
        out.append(f'<p class="my-eyebrow">{html_text(part["eyebrow"])}</p>')
    if part.get("title"):
        out.append(f"<h{level}>{html_text(part['title'])}</h{level}>")
    if part.get("lead"):
        out.append(f'<p class="my-lead">{html_text(part["lead"])}</p>')
    return f'<div class="my-head">{"".join(out)}</div>' if out else ""


def home_section(name: str, inner: str) -> str:
    return f'<section class="my-home my-{name}" id="{name}"><div class="my-wrap">{inner}</div></section>'


def domain_counts(notes: list[NoteInfo]) -> Counter:
    return Counter(d for n in notes for d in set(n.domains))


def home_hero(copy: dict, labels: dict[str, str], notes: list[NoteInfo], art: dict[str, str]) -> str:
    """Name, word, gloss, the two ways in, live counts; beside them the yantra with its five gates."""
    home, graph = copy["home"], copy["graph"]["title"] or "Graph"
    text = [f'<p class="my-eyebrow">{html_text(home["lead"])}</p>'] if home["lead"] else []
    text.append(f'<h1 class="my-wordmark">{wordmark(home["title"])}</h1>')
    word = []
    if home["word"] and art.get(WORD_ART):
        word.append(f'<span class="my-sa" lang="sa"><span class="my-sr">{html_text(home["word"])}</span>{art[WORD_ART]}</span>')
    elif home["word"]:
        word.append(f'<span class="my-sa my-sa-text" lang="sa">{html_text(home["word"])}</span>')
    if home["gloss"]:
        word.append(f'<p class="my-gloss">{html_text(home["gloss"])}</p>')
    if word:
        text.append(f'<div class="my-word">{"".join(word)}</div>')
    if home["tagline"]:
        text.append(f'<p class="my-tagline">{html_text(home["tagline"])}</p>')
    text.append('<p class="my-actions">'
                + home_link("graph", f"Enter the {html_text(graph.lower())}{ARROW}", "my-btn my-btn-signal")
                + home_link("#latest", "Read the latest notes", "my-btn") + "</p>")
    stats = [f"<span>Notes <b>{len(notes):03d}</b></span>", f"<span>Domains <b>{len(labels):02d}</b></span>"]
    stamps = [d for d in (as_datetime(n.modified) for n in notes) if d]
    if stamps:
        stats.append(f'<span class="my-live">Updated <b>{max(stamps).date().isoformat()}</b></span>')
    text.append(f'<p class="my-stats">{"".join(stats)}</p>')

    yantra = ""
    if art.get(HOME_ART):
        counts, pills, live = domain_counts(notes), [], []
        for key, label in labels.items():
            gate = (copy["domains"].get(key) or {}).get("gate")
            if not gate:
                continue
            if counts[key]:
                live.append(gate)
            pills.append(home_link(f"{DOMAIN_DIR}/{key}", f'<span class="my-dot"></span>{html_text(label)}',
                                   "my-pill is-live" if counts[key] else "my-pill", gate))
        pills.append(home_link("graph", f'<span class="my-dot"></span>{html_text(graph)}',
                               "my-pill my-pill-center is-live" if notes else "my-pill my-pill-center"))
        live.sort(key=GATES.index)
        yantra = f'<div class="my-yantra" data-live="{" ".join(live)}">{"".join(pills)}{art[HOME_ART]}</div>'
    return home_section("hero", f'<div class="my-hero-text">{"".join(text)}</div>{yantra}')


def home_ways(copy: dict, labels: dict[str, str], notes: list[NoteInfo], head: str | None = None) -> str:
    """Five ways in: the Graph at the centre, then one card per domain, in schema order."""
    graph = copy["graph"]
    title = graph["title"] or "Graph"
    card = f'<span class="my-card-text">{html_text(graph["card"])}</span>' if graph["card"] else ""
    center = home_link("graph", (
        f'<span class="my-card-top"><span class="my-card-label">Center · bindu</span>'
        f'<span class="my-card-count">{notes_text(len(notes))}</span></span>'
        '<span class="my-bindu" aria-hidden="true"><i></i><i></i><i></i><i></i></span>'
        f'<span class="my-card-body"><span class="my-card-title">{html_text(title)}</span>{card}</span>'
        f'<span class="my-card-go">Enter the {html_text(title.lower())}{ARROW}</span>'), "my-card my-way-center")
    counts, cards = domain_counts(notes), []
    for key, label in labels.items():
        entry = copy["domains"].get(key) or {}
        gate, count = entry.get("gate"), counts[key]
        about = f'<span class="my-card-text">{html_text(entry["description"])}</span>' if entry.get("description") else ""
        cards.append(home_link(f"{DOMAIN_DIR}/{key}", (
            '<span class="my-card-top"><span class="my-locator" aria-hidden="true"></span>'
            f'<span class="my-card-label">{f"{gate.capitalize()} gate" if gate else "Domain"}</span></span>'
            f'<span class="my-card-title">{html_text(label)}</span>{about}'
            f'<span class="my-card-status"><span class="my-dot"></span>{notes_text(count) if count else "First notes soon"}</span>'),
            "my-card my-way is-live" if count else "my-card my-way", gate or "none"))
    grid = f'<div class="my-ways-grid">{center}<div class="my-gates-grid">{"".join(cards)}</div></div>'
    return home_section("ways", (section_head(copy["home"]["ways"]) if head is None else head) + grid)


def home_latest(copy: dict, labels: dict[str, str], notes: list[NoteInfo]) -> str:
    """The newest notes as cards: domain and type, title, description, status and tags."""
    head = section_head(copy["home"]["latest"])
    graph = (copy["graph"]["title"] or "Graph").lower()
    if notes:
        head = (f'<div class="my-head-row">{head}'
                + home_link("graph", f"See every note in the {html_text(graph)}{ARROW}", "my-more") + "</div>")
    cards = []
    for n in newest_first(notes)[:LATEST_COUNT]:
        domain = next((labels[d] for d in n.domains if d in labels), "")
        top = (f'<span class="my-note-domain"><span class="my-dot"></span>{html_text(domain)}</span>' if domain else "<span></span>")
        status = (f'<span class="my-status" data-status="{html_text(n.status)}">{html_text(n.status.capitalize())}</span>'
                  if n.status else "<span></span>")
        tags = f'<span class="my-note-tags">{html_text(" ".join("#" + t for t in n.tags))}</span>' if n.tags else ""
        about = f'<span class="my-card-text">{html_text(n.description)}</span>' if n.description else ""
        cards.append(home_link(n.rel, (
            f'<span class="my-note-top">{top}<span>{html_text(n.type.capitalize())}</span></span>'
            f'<span class="my-card-title">{html_text(n.title)}</span>{about}'
            f'<span class="my-note-foot">{status}{tags}</span>'), "my-card my-note"))
    body = f'<div class="my-cards">{"".join(cards)}</div>' if cards else '<p class="my-lead">First notes soon.</p>'
    return home_section("latest", head + body)


def home_pipeline(copy: dict) -> str:
    """How this site is made: the steps from site_copy.yaml on a circuit trace."""
    part = copy["home"]["pipeline"]
    steps = part["steps"]
    if not steps:
        return ""
    n = len(steps)
    nodes = []
    for i, step in enumerate(steps):
        where = 100 * i / (n - 1) if n > 1 else 50
        nodes.append(f'<b class="{"is-gate" if step["gate"] else "my-node"}" style="left:{where:.4g}%"></b>')
    # the trace runs from the centre of the first step to the centre of the last (steps are 20px apart)
    edge = f"calc({50 / n:.4g}% - {20 * (n - 1) / (2 * n):.4g}px)"
    trace = (f'<div class="my-trace" aria-hidden="true" style="margin:0 {edge}"><i class="my-run"></i>'
             '<i class="my-run"></i><i class="my-run"></i>' + "".join(nodes) + "</div>")
    items = []
    for i, step in enumerate(steps, 1):
        label = f"{i:02d} · {step['name']}" if step["name"] else f"{i:02d}"
        gate = ' class="is-gate"' if step["gate"] else ""
        items.append(f"<li{gate}>"
                     f'<span class="my-step-label">{html_text(label)}</span>'
                     f'<span class="my-step-title">{html_text(step["title"])}</span>'
                     f'<span class="my-step-text">{html_text(step["text"])}</span></li>')
    return home_section("pipeline", section_head(part) + trace + f'<ol class="my-steps">{"".join(items)}</ol>')


def home_page(labels: dict[str, str], copy: dict, notes: list[NoteInfo], res: Result,
              art: dict[str, str] | None = None) -> None:
    lead = copy["home"]["lead"]
    about = f"notes on {human_list(list(labels.values()))}" if labels else "notes"
    description = f"{lead}: {about}." if lead else f"{about[0].upper()}{about[1:]}."
    fm = {
        "title": copy["home"]["title"],
        "description": description,
        "type": "index",
        "note_count": len(notes),
        "domain_count": len(labels),
    }
    stamps = [d for d in (as_datetime(n.modified) for n in notes) if d]
    if stamps:
        fm["modified"] = max(stamps).isoformat()
    generated_flags(fm)
    art = art or {}
    sections = [home_hero(copy, labels, notes, art), home_ways(copy, labels, notes),
                home_latest(copy, labels, notes), home_pipeline(copy)]
    res.files[HOME_PAGE] = render(fm, "\n\n".join(x for x in sections if x))
    res.generated += 1


# ------------------------------------------------------------------ the Graph page (M0.G10.S6)
# An orbit map drawn from the published notes: the centre (bindu), one hub per domain at its
# gate, each domain's notes on rings in its quarter, tags beyond the notes that use them.
# Lines, rings and light are one SVG; nodes are links laid over it; cards and the links a
# pointed-at node lights come from a small generated <style>. Filters are CSS only: no script.
GATE_ANGLE = {"north": -90.0, "east": 0.0, "south": 90.0, "west": 180.0}  # degrees; SVG y points down
HUB_R, NOTE_R, RING_STEP, TAG_STEP = 170.0, 300.0, 105.0, 110.0
RING_SIZE, NOTE_GAP, SECTOR = 7, 30.0, 80.0  # notes per ring, widest gap and spread (degrees)
LOOSE_ANGLES = (-45.0, 45.0, 135.0, -135.0)  # notes with no domain hub sit between the gates
MAP_MIN_W, MAP_MIN_H, MAX_PULSES = 760.0, 600.0, 60


@dataclass
class MapNode:
    id: str  # c, h-<gate>, n<k>, t<k>
    kind: str  # center, hub, note or tag
    x: float
    y: float
    label: str
    href: str
    gates: list[str] = field(default_factory=list)
    note: NoteInfo | None = None
    count: int = 0  # a hub's notes


@dataclass
class MapEdge:
    a: str
    b: str
    kind: str  # spoke (centre-hub), member (hub-note), link (note-note) or tag (note-tag)
    gates: list[str]
    d: str  # SVG path


def num(v: float) -> str:
    text = f"{v:.1f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def polar(r: float, deg: float) -> tuple[float, float]:
    t = math.radians(deg)
    return r * math.cos(t), r * math.sin(t)


def short_title(title: str, limit: int = 34) -> str:
    """A map label: the part before ': ' (or a dash), at most `limit` characters."""
    for sep in (": ", " — ", " – "):
        head = title.split(sep, 1)[0]
        if head != title and len(head) >= 6:
            title = head
            break
    if len(title) > limit:
        cut = title[:limit].rsplit(" ", 1)[0]
        title = (cut if len(cut) > limit // 2 else title[:limit]).rstrip(" ,;:") + "…"
    return title


def orbit_map(labels: dict[str, str], copy: dict, notes: list[NoteInfo]) -> tuple[list[MapNode], list[MapEdge]]:
    """Place every node and link. Deterministic: the same notes always give the same map."""
    center = MapNode("c", "center", 0.0, 0.0, copy["home"]["title"], "./")
    nodes: list[MapNode] = [center]
    hubs: dict[str, MapNode] = {}  # domain key -> hub, in schema order
    for key, label in labels.items():
        gate = (copy["domains"].get(key) or {}).get("gate")
        if gate in GATE_ANGLE:
            x, y = polar(HUB_R, GATE_ANGLE[gate])
            hubs[key] = MapNode(f"h-{gate}", "hub", x, y, label, f"{DOMAIN_DIR}/{key}", [gate],
                                count=sum(1 for n in notes if key in n.domains))
            nodes.append(hubs[key])

    groups: dict[str, list[NoteInfo]] = {key: [] for key in hubs}
    loose: list[NoteInfo] = []
    for n in sorted(notes, key=reading_order):
        home = next((d for d in n.domains if d in hubs), None)
        (groups[home] if home else loose).append(n)
    placed: dict[str, MapNode] = {}  # note path -> node

    def place(n: NoteInfo, x: float, y: float) -> None:
        gates = sorted({hubs[d].gates[0] for d in n.domains if d in hubs}, key=GATES.index)
        node = MapNode(f"n{len(placed) + 1}", "note", x, y, short_title(n.title), n.rel, gates, note=n)
        placed[n.rel] = node
        nodes.append(node)

    for key, members in groups.items():  # each domain's notes fill its quarter, ring by ring
        base = GATE_ANGLE[hubs[key].gates[0]]
        for k in range(0, len(members), RING_SIZE):
            ring = members[k:k + RING_SIZE]
            r = NOTE_R + (k // RING_SIZE) * RING_STEP
            gap = min(NOTE_GAP, SECTOR / (len(ring) - 1)) if len(ring) > 1 else 0.0
            for i, n in enumerate(ring):
                place(n, *polar(r, base + (i - (len(ring) - 1) / 2) * gap))
    for i, n in enumerate(loose):
        place(n, *polar(NOTE_R + (i // len(LOOSE_ANGLES)) * RING_STEP, LOOSE_ANGLES[i % len(LOOSE_ANGLES)]))

    users: dict[str, list[MapNode]] = {}
    for node in placed.values():
        for t in node.note.tags:
            users.setdefault(t, []).append(node)
    tags: dict[str, MapNode] = {}
    for tag, who in sorted(users.items()):  # a tag sits beyond the notes that use it
        sx = sum(u.x / math.hypot(u.x, u.y) for u in who)
        sy = sum(u.y / math.hypot(u.x, u.y) for u in who)
        first = who[0]
        angle = math.degrees(math.atan2(sy, sx) if abs(sx) + abs(sy) > 1e-6 else math.atan2(first.y, first.x))
        r = max(math.hypot(u.x, u.y) for u in who) + TAG_STEP
        x, y = polar(r, angle)
        while any(math.hypot(x - t.x, y - t.y) < 70 for t in tags.values()):
            r += 55
            x, y = polar(r, angle)
        gates = sorted({g for u in who for g in u.gates}, key=GATES.index)
        tags[tag] = MapNode(f"t{len(tags) + 1}", "tag", x, y, f"#{tag}", f"tags/{tag}", gates)
        nodes.append(tags[tag])

    def line(a: MapNode, b: MapNode) -> str:
        return f"M{num(a.x)} {num(a.y)}L{num(b.x)} {num(b.y)}"

    edges = [MapEdge("c", hub.id, "spoke", hub.gates, line(center, hub)) for hub in hubs.values()]
    for node in placed.values():
        mine = [hubs[d] for d in dict.fromkeys(node.note.domains) if d in hubs]
        for hub in mine:
            edges.append(MapEdge(hub.id, node.id, "member", hub.gates, line(hub, node)))
        if not mine:
            edges.append(MapEdge("c", node.id, "member", [], line(center, node)))
    pairs: set[tuple[str, str]] = set()
    for node in placed.values():
        for target in node.note.links:
            other = placed.get(target)
            pair = tuple(sorted((node.id, other.id))) if other and other is not node else None
            if pair and pair not in pairs:
                pairs.add(pair)
                mx, my = (node.x + other.x) * 0.35, (node.y + other.y) * 0.35  # bend toward the centre
                gates = sorted(set(node.gates) | set(other.gates), key=GATES.index)
                edges.append(MapEdge(node.id, other.id, "link", gates,
                                     f"M{num(node.x)} {num(node.y)}Q{num(mx)} {num(my)} {num(other.x)} {num(other.y)}"))
    for tag, who in sorted(users.items()):
        for u in who:
            edges.append(MapEdge(u.id, tags[tag].id, "tag", u.gates, line(u, tags[tag])))
    return nodes, edges


def map_box(nodes: list[MapNode]) -> tuple[float, float, float, float]:
    """The viewBox: every node with room for its label, never smaller than MAP_MIN_W x MAP_MIN_H."""
    x0 = y0 = math.inf
    x1 = y1 = -math.inf
    for n in nodes:
        if n.kind == "tag":
            box = (n.x - 26, n.y - 26, n.x + 132, n.y + 26)
        else:
            half = 80 if n.kind == "center" else 104
            box = (n.x - half, n.y - 42, n.x + half, n.y + 86)
        x0, y0, x1, y1 = min(x0, box[0]), min(y0, box[1]), max(x1, box[2]), max(y1, box[3])
    edge = NOTE_R + 12  # the main orbit is always whole
    x0, y0, x1, y1 = min(x0, -edge), min(y0, -edge), max(x1, edge), max(y1, edge)
    if x1 - x0 < MAP_MIN_W:
        grow = (MAP_MIN_W - (x1 - x0)) / 2
        x0, x1 = x0 - grow, x1 + grow
    if y1 - y0 < MAP_MIN_H:
        grow = (MAP_MIN_H - (y1 - y0)) / 2
        y0, y1 = y0 - grow, y1 + grow
    return x0, y0, x1 - x0, y1 - y0


def node_attrs(n: MapNode) -> str:
    gates = f' data-gates="{" ".join(n.gates)}"' if n.kind != "center" else ""
    status = f' data-status="{html_text(n.note.status)}"' if n.note and n.note.status else ""
    return f'data-node="{n.id}"{gates}{status}'


def map_node(n: MapNode, box: tuple[float, float, float, float]) -> str:
    x0, y0, w, h = box
    where = f"left:{100 * (n.x - x0) / w:.2f}%;top:{100 * (n.y - y0) / h:.2f}%"
    kind = f"is-{n.kind}" + (" is-empty" if n.kind == "hub" and not n.count else "")
    sub = ""
    if n.kind == "hub":
        sub = f"<small>{notes_text(n.count) if n.count else 'awaiting first note'}</small>"
    named = f' aria-label="{html_text(n.note.title)}"' if n.note else ""
    return (f'<a class="my-gn {kind}" {node_attrs(n)} href="{html_text(n.href)}" style="{where}"{named} '
            f'data-no-popover="true"><span class="my-gn-mark"></span>'
            f'<span class="my-gn-label">{html_text(n.label)}{sub}</span></a>')


def map_card(n: MapNode, labels: dict[str, str], box: tuple[float, float, float, float]) -> str:
    """The preview shown while a note is pointed at, in the corner farthest from it."""
    x0, y0, w, h = box
    place = ("b" if (n.y - y0) / h < 0.5 else "t") + ("r" if (n.x - x0) / w < 0.5 else "l")
    note = n.note
    domain = next((labels[d] for d in note.domains if d in labels), "")
    top = (f'<span class="my-note-domain"><span class="my-dot"></span>{html_text(domain)}</span>' if domain else "<span></span>")
    status = (f'<span class="my-status" data-status="{html_text(note.status)}">{html_text(note.status.capitalize())}</span>'
              if note.status else "<span></span>")
    tags = f'<span class="my-note-tags">{html_text(" ".join("#" + t for t in note.tags))}</span>' if note.tags else ""
    about = f'<span class="my-card-text">{html_text(note.description)}</span>' if note.description else ""
    return (f'<div class="my-peek" data-node="{n.id}" data-place="{place}" aria-hidden="true">'
            f'<span class="my-note-top">{top}<span>{html_text(note.type.capitalize())}</span></span>'
            f'<span class="my-card-title">{html_text(note.title)}</span>{about}'
            f'<span class="my-note-foot">{status}{tags}</span></div>')


def map_style(nodes: list[MapNode], edges: list[MapEdge]) -> str:
    """Per-node rules: pointing at a node lights its links and neighbours and shows its card."""
    near: dict[str, set[str]] = {n.id: {n.id} for n in nodes}
    for e in edges:
        near[e.a].add(e.b)
        near[e.b].add(e.a)
    rules = []
    for n in nodes:
        on = f'.my-graph .my-map:has([data-node="{n.id}"]:is(:hover,:focus-visible))'
        rules.append(f'{on} .my-e[data-ends~="{n.id}"]{{opacity:1;color:var(--my-signal)}}')
        lit = ",".join(f'[data-node="{m}"]' for m in sorted(near[n.id]))
        rules.append(f"{on} :is({lit}){{opacity:1}}")
        if n.kind == "note":
            rules.append(f'{on} .my-peek[data-node="{n.id}"]{{display:flex}}')
    return "<style>" + "".join(rules) + "</style>"


def map_art(nodes: list[MapNode], edges: list[MapEdge], box: tuple[float, float, float, float]) -> str:
    """Rings, links and the light that runs along them, as one SVG behind the nodes."""
    x0, y0, w, h = box
    reach = max([math.hypot(n.x, n.y) for n in nodes] + [NOTE_R])
    rings = ('<g class="e-m my-map-rings" fill="none">'
             f'<circle r="{num(HUB_R)}" stroke-dasharray="2 6"/><circle r="{num(NOTE_R)}"/>'
             f'<circle r="{num(NOTE_R + RING_STEP)}" stroke-dasharray="2 6"/></g>'
             f'<g class="my-rot e-m my-map-outer" style="animation-duration:240s">'
             f'<circle r="{num(reach + 70)}" stroke-width="10" stroke-dasharray="1.2 9"/></g>')
    empty = {n.id for n in nodes if n.kind == "hub" and not n.count}  # as on the yantra: no light to an empty gate
    parts = []
    for i, e in enumerate(edges):
        dark = e.kind == "spoke" and e.b in empty
        pulse = ""
        if e.kind != "tag" and not dark and i < MAX_PULSES:
            pulse = (f'<path class="my-e-pulse" d="{e.d}" pathLength="100" stroke-dasharray="8 92" '
                     f'style="animation-duration:{3.2 + (i % 4) * 0.5:.1f}s;animation-delay:-{i * 0.45:.2f}s"/>')
        parts.append(f'<g class="my-e is-{e.kind}{" is-empty" if dark else ""}" data-ends="{e.a} {e.b}" '
                     f'data-gates="{" ".join(e.gates)}"><path class="my-e-line" d="{e.d}"/>{pulse}</g>')
    return (f'<svg class="my-emblem my-map-art" viewBox="{num(x0)} {num(y0)} {num(w)} {num(h)}" fill="none" '
            'aria-hidden="true" xmlns="http://www.w3.org/2000/svg"><defs><filter id="g-map" '
            f'filterUnits="userSpaceOnUse" x="{num(x0)}" y="{num(y0)}" width="{num(w)}" height="{num(h)}">'
            '<feGaussianBlur stdDeviation="3" result="b"/><feMerge><feMergeNode in="b"/>'
            '<feMergeNode in="SourceGraphic"/></feMerge></filter></defs>'
            f'{rings}<g class="my-map-edges">{"".join(parts)}</g></svg>')


LEGEND = (('<span class="my-lg is-hub">Domain hub</span>'
           '<span class="my-lg is-hub is-empty">Domain awaiting its first note</span>'
           '<span class="my-lg is-note" data-status="seedling">Note, seedling</span>'
           '<span class="my-lg is-note" data-status="growing">Note, growing</span>'
           '<span class="my-lg is-note" data-status="stable">Note, stable</span>'
           '<span class="my-lg is-tag">Tag</span>'))


def graph_panel(copy: dict, labels: dict[str, str], notes: list[NoteInfo],
                nodes: list[MapNode], edges: list[MapEdge]) -> str:
    graph = copy["graph"]
    intro = ('<div class="my-graph-intro"><p class="my-eyebrow">Center · bindu</p>'
             f'<h1>{html_text(graph["title"] or "Graph")}</h1>'
             + (f'<p class="my-lead">{html_text(graph["lead"])}</p>' if graph["lead"] else "") + "</div>")
    choices = ['<input type="radio" name="my-gf" id="my-gf-all" checked>'
               f'<label for="my-gf-all">All<b>{len(notes):03d}</b></label>']
    for hub in (n for n in nodes if n.kind == "hub"):
        gate, live = hub.gates[0], ' class="is-live"' if hub.count else ""
        choices.append(f'<input type="radio" name="my-gf" id="my-gf-{gate}">'
                       f'<label for="my-gf-{gate}"{live}>'
                       f'<span class="my-dot"></span>{html_text(hub.label)}<b>{hub.count:03d}</b></label>')
    filters = f'<fieldset class="my-filter"><legend>Domains</legend>{"".join(choices)}</fieldset>'
    tags = ('<div class="my-tags-toggle"><input type="checkbox" id="my-gt" checked>'
            '<label for="my-gt"><span class="my-switch"></span>Show tags</label></div>')
    legend = f'<div class="my-legend"><span class="my-legend-title">Legend</span>{LEGEND}</div>'
    count = f'<p class="my-graph-count">Nodes <b>{len(nodes)}</b> · Links <b>{len(edges)}</b></p>'
    hint = '<p class="my-graph-hint">Point at a node to light its links. Click to open it.</p>'
    return f'<aside class="my-graph-panel">{intro}{filters}{tags}{legend}{count}{hint}</aside>'


def graph_list(copy: dict, labels: dict[str, str], notes: list[NoteInfo]) -> str:
    """The same notes as a list, by gate: for phones, for screen readers, for search engines."""
    head = section_head({"title": copy["graph"]["list"]})
    blocks = []
    for key, label in labels.items():
        gate = (copy["domains"].get(key) or {}).get("gate")
        members = sorted((n for n in notes if key in n.domains), key=reading_order)
        where = f"{gate.capitalize()} gate" if gate else "Domain"
        top = home_link(f"{DOMAIN_DIR}/{key}", f'<span class="my-card-label">{where}</span>'
                        f'<span class="my-card-title">{html_text(label)}</span>'
                        f'<span class="my-card-count">{notes_text(len(members)) if members else "First notes soon"}</span>',
                        "my-list-head")
        items = "".join(f'<li><a href="{html_text(n.rel)}">{html_text(n.title)}</a>'
                        f'<span>{html_text(" · ".join(x for x in (n.type.capitalize(), n.status.capitalize()) if x))}</span></li>'
                        for n in members)
        blocks.append(f'<div class="my-list{" is-live" if members else ""}" data-gate="{gate or "none"}">'
                      f'{top}{f"<ul>{items}</ul>" if items else ""}</div>')
    loose = sorted((n for n in notes if not any(d in labels for d in n.domains)), key=reading_order)
    if loose:
        items = "".join(f'<li><a href="{html_text(n.rel)}">{html_text(n.title)}</a></li>' for n in loose)
        blocks.append(f'<div class="my-list is-live" data-gate="none"><span class="my-list-head">'
                      f'<span class="my-card-title">Other notes</span></span><ul>{items}</ul></div>')
    return home_section("graph-list", head + f'<div class="my-lists">{"".join(blocks)}</div>')


def graph_page(labels: dict[str, str], copy: dict, notes: list[NoteInfo], res: Result) -> None:
    """The centre of the yantra: every published note on one map, then the same as a list."""
    graph = copy["graph"]
    fm = {
        "title": graph["title"] or "Graph",
        "description": graph["description"] or "Every published note and how they link.",
        "type": "index",
        "note_count": len(notes),
    }
    stamps = [d for d in (as_datetime(n.modified) for n in notes) if d]
    if stamps:
        fm["modified"] = max(stamps).isoformat()
    generated_flags(fm)
    nodes, edges = orbit_map(labels, copy, notes)
    box = map_box(nodes)
    ratio = box[2] / box[3]
    cards = "".join(map_card(n, labels, box) for n in nodes if n.kind == "note")
    the_map = (f'<div class="my-map" role="group" aria-label="Map of the published notes" '
               f'style="aspect-ratio:{num(box[2])}/{num(box[3])};width:min(100%,calc((100vh - 150px) * {ratio:.4f}))">'
               + map_art(nodes, edges, box) + "".join(map_node(n, box) for n in nodes) + cards + "</div>")
    page = home_section("graph", graph_panel(copy, labels, notes, nodes, edges) + the_map)
    body = "\n\n".join([map_style(nodes, edges), page, graph_list(copy, labels, notes)])
    res.files[GRAPH_PAGE] = render(fm, body)
    res.generated += 1


def gates_page(labels: dict[str, str], copy: dict, notes: list[NoteInfo], res: Result) -> None:
    """domains/: the folder the gate pages live in, shown as their cards (a gate page's breadcrumb leads here)."""
    gates = copy["gates"]
    fm = {
        "title": gates["title"] or "Gates",
        "description": gates["description"] or "One page per domain.",
        "type": "index",
        "note_count": len(notes),
    }
    generated_flags(fm)
    head = section_head({"eyebrow": copy["home"]["ways"]["eyebrow"], "title": fm["title"], "lead": fm["description"]}, level=1)
    res.files[GATES_PAGE] = render(fm, home_ways(copy, labels, notes, head))
    res.generated += 1


def reserved(rel: str) -> bool:
    low = rel.lower()
    return low in (HOME_PAGE, GRAPH_PAGE) or low.startswith(DOMAIN_DIR + "/")


# ------------------------------------------------------------------ the export
def plan_export(source: Path, copy: dict | None = None, emblems: Path | None = None) -> Result:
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
        links: set[str] = set()
        body = rewrite_links(context_box(body), rel, linker, res, used_assets, links)
        if not fm_out.get("description"):
            derived = derive_description(body)
            if derived:
                fm_out["description"] = derived
                fm_out = {k: fm_out[k] for k in PUBLIC_FIELDS if k in fm_out}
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
            description=str(fm_out.get("description") or ""),
            tags=[str(t) for t in fm_out.get("tags") or []] if isinstance(fm_out.get("tags"), list) else [],
            links=sorted(links - {rel}),
        ))
    for rel in sorted(used_assets):
        res.copies[rel] = str(source / rel)
    res.assets = len(used_assets)

    if copy is not None:
        labels = load_domain_labels(source)
        domain_pages(labels, copy, infos, res, emblems)
        art: dict[str, str] = {}
        if emblems is not None:
            wanted = [(HOME_ART, "the home page has no yantra")]
            if copy["home"]["word"]:
                wanted.append((WORD_ART, "the home page shows the word as plain text"))
            for name, effect in wanted:
                svg = read_art(emblems, name)
                if svg is None:
                    res.warnings.append(f"no {name} in {emblems}; {effect}")
                else:
                    art[name] = svg
        home_page(labels, copy, infos, res, art)
        graph_page(labels, copy, infos, res)
        gates_page(labels, copy, infos, res)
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
    ap.add_argument("--emblems", type=Path, default=EMBLEMS, help="folder of art: <gate>.svg, yantra.svg, yantra_sa.svg")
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

    res = plan_export(source, copy, args.emblems)
    dates = f"Dates from git for {res.dated} of {res.published} published notes"
    summary = (
        f"Scanned {res.scanned} notes: {res.published} published, {res.unpublished} not published, "
        f"{res.invalid} without valid front-matter. {res.assets} attachments, "
        f"{res.unwrapped} links to unpublished notes turned into plain text. "
        f"Generated {res.generated} pages (home, graph, gates and domains). "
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
