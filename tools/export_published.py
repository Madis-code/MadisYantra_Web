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
     - links to unpublished notes become plain text, so no dead links or ghost graph nodes.
  4. Copies only the attachments that published notes actually use.
  5. Writes everything only if no problems were found, so the output is never half-done.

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
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

import yaml

SITE_ROOT = Path(__file__).resolve().parents[1]
MARKER = ".madisyantra_export"  # marks a folder this script created and may clean
NOTE_SUFFIX = ".md"
SKIP_DIRS = {".git", ".github", ".obsidian", ".vscode", ".venv", "venv", "build", "node_modules", "__pycache__"}

# Front-matter fields allowed onto the public website, in output order.
# Default deny: any other field (e.g. `source`, which can name a private repo) is dropped.
# Add a field here only after deciding it is safe to show the world.
PUBLIC_FIELDS = ["title", "aliases", "description", "date", "domain", "type", "status", "tags", "publish"]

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
class Result:
    scanned: int = 0
    published: int = 0
    unpublished: int = 0
    invalid: int = 0
    assets: int = 0
    unwrapped: int = 0
    problems: list[str] = field(default_factory=list)  # only ever about published notes
    files: dict[str, str] = field(default_factory=dict)  # out path -> note text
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
    lines = text.lstrip("﻿").replace("\r\n", "\n").split("\n")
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


def render(fm: dict, body: str) -> str:
    head = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True, default_flow_style=None).strip()
    return f"---\n{head}\n---\n\n{body.rstrip()}\n"


# ------------------------------------------------------------------ the export
def plan_export(source: Path) -> Result:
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

    linker = Linker(list(parsed), assets)
    used_assets: set[str] = set()
    for rel, (fm, body) in parsed.items():
        fm_out, body = public_front_matter(fm, body)
        body = rewrite_links(body, rel, linker, res, used_assets)
        res.files[rel] = render(fm_out, body)
    for rel in sorted(used_assets):
        res.copies[rel] = str(source / rel)
    res.assets = len(used_assets)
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
    ap.add_argument("--list", action="store_true", help="also list the published notes (never unpublished ones)")
    args = ap.parse_args(argv)
    source, out = args.source.resolve(), args.out.resolve()

    if not (source / "_meta" / "note_schema.yaml").is_file():
        print(f"setup problem: {source} does not look like Core_Concepts (no _meta/note_schema.yaml)", file=sys.stderr)
        return 2
    try:
        check_out_dir(out, [SITE_ROOT, source])
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2

    res = plan_export(source)
    summary = (
        f"Scanned {res.scanned} notes: {res.published} published, {res.unpublished} not published, "
        f"{res.invalid} without valid front-matter. {res.assets} attachments, "
        f"{res.unwrapped} links to unpublished notes turned into plain text."
    )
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
