"""Tests for tools/export_published.py, the export gate.

Each test builds a tiny Core_Concepts-like vault in a temporary folder and
checks exactly what reaches the output folder.
Run from the repo root:  python -m pytest tools/tests -q
"""
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import export_published as ex  # noqa: E402

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

SCHEMA = """version: 1
fields:
  domain:
    values:
      embedded_systems: Embedded Systems
      agentic_ai: Agentic AI
"""

COPY = """home:
  title: MadisYantra
  lead: A knowledge instrument
  word: यन्त्र
  gloss: "yantra: an instrument."
  tagline: ""
  ways: {eyebrow: Five ways in, title: Enter through any gate., lead: Every path meets at the center.}
  latest: {eyebrow: Freshly published, title: Latest notes}
  pipeline:
    eyebrow: How this site is made
    title: Written in private.
    lead: Nothing leaves unless it is marked.
    steps:
      - {name: Write, title: Private vault, text: Notes stay private by default.}
      - {name: Gate, title: "publish: true", text: Only marked notes leave., gate: true}
graph:
  title: Graph
  description: Every note at the center.
  card: Every note on one map.
  lead: Every published note.
  list: Every note, by gate
domains:
  embedded_systems:
    gate: west
    description: "Microcontrollers and the C beneath them."
  agentic_ai:
    gate: north
    description: "Agents that check their own work."
"""


def note(publish="true", extra="", body="# Title\n\nText.\n", domain="[agentic_ai]", type_="concept"):
    return (
        "---\n"
        f"domain: {domain}\n"
        f"type: {type_}\n"
        "status: growing\n"
        f"publish: {publish}\n"
        "source: Secret_Client_Repo\n"
        "tags: [reliability]\n"
        f"{extra}"
        "---\n\n"
        f"{body}"
    )


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "Core_Concepts"
    (root / "_meta").mkdir(parents=True)
    (root / "_meta" / "note_schema.yaml").write_text("version: 1\n")
    return root


@pytest.fixture
def site(vault: Path, tmp_path: Path) -> Path:
    """A vault whose schema has two domains, plus wording for both."""
    (vault / "_meta" / "note_schema.yaml").write_text(SCHEMA)
    copy = tmp_path / "site_copy.yaml"
    copy.write_text(COPY)
    return copy


@pytest.fixture
def out(tmp_path: Path) -> Path:
    return tmp_path / "build" / "content"


def put(root: Path, rel: str, text: str | bytes) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        p.write_bytes(text)
    else:
        p.write_text(text, encoding="utf-8")


def run(vault: Path, out: Path, copy: Path | None = None, *extra: str) -> int:
    args = ["--source", str(vault), "--out", str(out), *extra]
    if copy is not None:
        args += ["--site-copy", str(copy)]
    return ex.main(args)


def is_generated(rel: str) -> bool:
    return rel in (ex.HOME_PAGE, ex.GRAPH_PAGE) or rel.startswith(ex.DOMAIN_DIR + "/")  # domains/ holds the Gates page too


def blocks(path: Path) -> list[str]:
    """The body of a generated page, split at blank lines (one Markdown block each)."""
    return path.read_text(encoding="utf-8").split("---\n", 2)[2].strip().split("\n\n")


def section(path: Path, name: str) -> str:
    """One home-page section: the block that starts with <section class="my-home my-<name>"."""
    found = [b for b in blocks(path) if b.startswith(f'<section class="my-home my-{name}"')]
    assert len(found) == 1, f"expected one {name} section"
    return found[0]


def exported(out: Path) -> set[str]:
    """Notes and attachments copied from the vault (generated pages left out)."""
    rels = {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file() and p.name != ex.MARKER}
    return {r for r in rels if not is_generated(r)}


def front_matter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    return yaml.safe_load(text.split("---\n")[1])


def git(root: Path, *args: str, when: str | None = None) -> None:
    env = dict(os.environ)
    env.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"})
    if when:
        env.update({"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})
    subprocess.run(["git", "-C", str(root), "-c", "commit.gpgsign=false", *args],
                   check=True, capture_output=True, env=env)


def commit(root: Path, when: str) -> None:
    git(root, "add", "-A")
    git(root, "commit", "-q", "--no-verify", "-m", "change", when=when)


# ---------------------------------------------------------------- what gets published
def test_only_real_true_is_published(vault, out):
    put(vault, "AI/a/a.md", note("true"))
    put(vault, "AI/b/b.md", note("false"))
    put(vault, "AI/c/c.md", note('"true"'))      # text, not a boolean
    put(vault, "AI/d/d.md", note("yes"))         # YAML 1.1 trap
    put(vault, "AI/e/e.md", "# no front-matter\n")
    put(vault, "AI/f/f.md", note("true").replace("publish: true\n", ""))  # missing
    assert run(vault, out) == 0
    assert exported(out) == {"AI/a/a.md"}


def test_private_fields_are_dropped(vault, out):
    put(vault, "AI/a/a.md", note(extra="lesson: 1\n"))
    run(vault, out)
    text = (out / "AI/a/a.md").read_text()
    assert "Secret_Client_Repo" not in text
    assert "source:" not in text and "lesson:" not in text
    assert "publish: true" in text and "domain: [agentic_ai]" in text


def test_heading_becomes_title(vault, out):
    put(vault, "Languages/cpp/01/notes.md", note(body="# 01.02 — References\n\nBody.\n"))
    run(vault, out)
    text = (out / "Languages/cpp/01/notes.md").read_text()
    assert "title: 01.02 — References" in text
    assert "# 01.02" not in text and "Body." in text


# ---------------------------------------------------------------- links
def test_links_to_unpublished_notes_become_text(vault, out):
    put(vault, "AI/pub/pub.md", note())
    put(vault, "AI/priv/client_x_notes.md", note("false"))
    put(vault, "AI/a/a.md", note(body=(
        "# A\n\nSee [[pub]] and [[client_x_notes]] and [[client_x_notes|our work]].\n"
        "Also [md](../priv/client_x_notes.md) and ![[client_x_notes]].\n"
    )))
    assert run(vault, out) == 0
    text = (out / "AI/a/a.md").read_text()
    assert "[[AI/pub/pub|pub]]" in text
    assert "[[client_x_notes" not in text and "../priv/" not in text
    assert "and client_x_notes and our work." in text
    assert "Also md and ." in text


def test_links_inside_code_are_untouched(vault, out):
    body = "# A\n\nUse `[[secret]]` inline.\n\n```markdown\n[[secret]]\n```\n"
    put(vault, "AI/a/a.md", note(body=body))
    run(vault, out)
    text = (out / "AI/a/a.md").read_text()
    assert "`[[secret]]`" in text and "```markdown\n[[secret]]\n```" in text


# ---------------------------------------------------------------- attachments
def test_only_used_attachments_are_copied(vault, out):
    put(vault, "_attachments/used.png", b"img")
    put(vault, "_attachments/unused.png", b"img")
    put(vault, "AI/a/diagram.svg", b"<svg/>")
    put(vault, "AI/a/a.md", note(body="# A\n\n![[used.png]]\n\n![d](diagram.svg)\n"))
    assert run(vault, out) == 0
    assert exported(out) == {"AI/a/a.md", "_attachments/used.png", "AI/a/diagram.svg"}


def test_attachment_of_unpublished_note_is_not_copied(vault, out):
    put(vault, "_attachments/private.png", b"img")
    put(vault, "AI/p/p.md", note("false", body="# P\n\n![[private.png]]\n"))
    put(vault, "AI/a/a.md", note())
    run(vault, out)
    assert "_attachments/private.png" not in exported(out)


def test_missing_attachment_fails_and_writes_nothing(vault, out):
    put(vault, "AI/a/a.md", note(body="# A\n\n![[ghost.png]]\n"))
    assert run(vault, out) == 1
    assert not out.exists()


def test_link_outside_repo_is_refused(vault, out):
    put(vault, "AI/a/a.md", note(body="# A\n\n![x](../../../outside.png)\n"))
    assert run(vault, out) == 1


# ---------------------------------------------------------------- output folder safety
def test_out_inside_site_repo_is_refused(vault):
    assert run(vault, ex.SITE_ROOT / "content") == 2


def test_out_inside_source_is_refused(vault):
    assert run(vault, vault / "export") == 2


def test_out_containing_source_is_refused(vault):
    assert run(vault, vault.parent) == 2


def test_foreign_non_empty_out_is_refused(vault, out):
    put(out, "my_important_file.txt", "keep me")
    put(vault, "AI/a/a.md", note())
    assert run(vault, out) == 2
    assert (out / "my_important_file.txt").exists()


def test_own_previous_export_is_replaced(vault, out):
    put(vault, "AI/a/a.md", note())
    put(vault, "AI/b/b.md", note())
    run(vault, out)
    (vault / "AI/b/b.md").write_text(note("false"))
    assert run(vault, out) == 0
    assert exported(out) == {"AI/a/a.md"}


# ---------------------------------------------------------------- logs
def test_logs_never_name_unpublished_notes(vault, out, capsys):
    put(vault, "AI/secret_customer/secret_customer.md", note("false"))
    put(vault, "AI/a/a.md", note(body="# A\n\nSee [[secret_customer]].\n"))
    ex.main(["--source", str(vault), "--out", str(out), "--list"])
    logs = capsys.readouterr()
    assert "secret_customer" not in logs.out + logs.err
    assert "1 published, 1 not published" in logs.out


def test_not_a_core_concepts_folder(tmp_path, out):
    assert ex.main(["--source", str(tmp_path), "--out", str(out)]) == 2


# ---------------------------------------------------------------- generated pages (M0.G10.S2)
def test_home_and_domain_pages_are_generated(vault, site, out):
    put(vault, "AI/a/a.md", note(body="# Agent A\n\nText.\n"))
    assert run(vault, out, site) == 0
    home = front_matter(out / "index.md")
    assert home["title"] == "MadisYantra" and home["publish"] is True and home["type"] == "index"
    assert home["description"] == "A knowledge instrument: notes on Embedded Systems and Agentic AI."
    assert home["note_count"] == 1 and home["domain_count"] == 2
    ways = section(out / "index.md", "ways")
    assert '<a class="my-card my-way is-live" data-gate="north" href="domains/agentic_ai" data-no-popover="true">' in ways
    assert "001 note</span>" in ways
    assert 'href="AI/a/a.md"' in section(out / "index.md", "latest")
    page = front_matter(out / "domains/agentic_ai.md")
    assert page["title"] == "Agentic AI" and page["gate"] == "north"
    assert page["description"] == "Agents that check their own work."
    assert page["domain"] == ["agentic_ai"] and page["note_count"] == 1 and page["publish"] is True


def test_domain_page_lists_lessons_first(vault, site, out):
    put(vault, "AI/z/z.md", note(body="# Zeta concept\n"))
    put(vault, "AI/l2/l2.md", note(type_="lesson", extra="lesson: 2\n", body="# Second lesson\n"))
    put(vault, "AI/l1/l1.md", note(type_="lesson", extra="lesson: 1\n", body="# First lesson\n"))
    put(vault, "AI/a/a.md", note(body="# Alpha concept\n"))
    assert run(vault, out, site) == 0
    text = (out / "domains/agentic_ai.md").read_text()
    order = [text.index(t) for t in ("First lesson", "Second lesson", "Alpha concept", "Zeta concept")]
    assert order == sorted(order)
    assert front_matter(out / "domains/agentic_ai.md")["type_counts"] == {"lesson": 2, "concept": 2}
    assert "lesson:" not in (out / "AI/l1/l1.md").read_text()  # used for order, never published


def test_empty_domain_says_first_notes_soon(vault, site, out):
    put(vault, "AI/a/a.md", note())
    assert run(vault, out, site) == 0
    page = front_matter(out / "domains/embedded_systems.md")
    assert page["note_count"] == 0 and page["gate"] == "west"
    assert "First notes soon." in (out / "domains/embedded_systems.md").read_text()
    ways = section(out / "index.md", "ways")
    west = ways.split('data-gate="west"')[1].split("</a>")[0]
    assert "First notes soon" in west and '<a class="my-card my-way" data-gate="west"' in ways


def test_unpublished_notes_never_reach_generated_pages(vault, site, out, capsys):
    put(vault, "AI/secret_plan/secret_plan.md", note("false", body="# Secret plan\n"))
    put(vault, "AI/a/a.md", note())
    assert run(vault, out, site, "--list") == 0
    for rel in ("index.md", "graph.md", "domains/agentic_ai.md", "domains/embedded_systems.md"):
        text = (out / rel).read_text()
        assert "secret" not in text.lower()
    assert front_matter(out / "domains/agentic_ai.md")["note_count"] == 1
    assert "secret" not in capsys.readouterr().out.lower()


@pytest.mark.parametrize("rel", ["index.md", "graph.md", "domains/agentic_ai.md", "Domains/x.md"])
def test_reserved_paths_are_refused(vault, site, out, rel):
    put(vault, rel, note())
    assert run(vault, out, site) == 1
    assert not out.exists()


def test_domain_without_wording_still_gets_a_page(vault, site, out, capsys):
    site.write_text(COPY.split("  agentic_ai:")[0])  # wording for embedded_systems only
    put(vault, "AI/a/a.md", note())
    assert run(vault, out, site) == 0
    page = front_matter(out / "domains/agentic_ai.md")
    assert "gate" not in page and page["description"] == "Notes on Agentic AI."
    assert "no wording for domain 'agentic_ai'" in capsys.readouterr().out


def test_two_domains_on_one_gate_is_refused(vault, site, out):
    site.write_text(COPY.replace("gate: west", "gate: north"))
    put(vault, "AI/a/a.md", note())
    assert run(vault, out, site) == 2


# ---------------------------------------------------------------- dates (M0.G10.S2)
def test_no_git_means_no_dates(vault, site, out, capsys):
    put(vault, "AI/a/a.md", note())
    assert run(vault, out, site) == 0
    fm = front_matter(out / "AI/a/a.md")
    assert "created" not in fm and "modified" not in fm
    assert "Dates from git for 0 of 1 published notes (the source is not a git checkout)" in capsys.readouterr().out


@needs_git
def test_dates_come_from_git_and_follow_renames(vault, site, out):
    git(vault, "init", "-q")
    put(vault, "AI/old/old.md", note(body="# A\n\nFirst.\n"))
    commit(vault, "2026-11-01T10:00:00+05:30")
    (vault / "AI/new").mkdir(parents=True)
    (vault / "AI/old/old.md").rename(vault / "AI/new/new.md")
    commit(vault, "2026-11-20T10:00:00+05:30")
    put(vault, "AI/new/new.md", note(body="# A\n\nFirst. Second.\n"))
    commit(vault, "2026-12-13T09:00:00+05:30")
    assert run(vault, out, site) == 0
    fm = front_matter(out / "AI/new/new.md")
    assert str(fm["created"]).startswith("2026-11-01T10:00:00")
    assert str(fm["modified"]).startswith("2026-12-13T09:00:00")
    assert str(front_matter(out / "domains/agentic_ai.md")["modified"]).startswith("2026-12-13T")


@needs_git
def test_dates_written_in_the_note_win(vault, site, out):
    git(vault, "init", "-q")
    put(vault, "AI/a/a.md", note(extra="created: 2025-01-02\n"))
    commit(vault, "2026-11-01T10:00:00+05:30")
    assert run(vault, out, site) == 0
    fm = front_matter(out / "AI/a/a.md")
    assert str(fm["created"]) == "2025-01-02"
    assert str(fm["modified"]).startswith("2026-11-01T10:00:00")


@needs_git
def test_shallow_history_skips_dates(vault, site, out, tmp_path, capsys):
    git(vault, "init", "-q")
    put(vault, "AI/a/a.md", note())
    commit(vault, "2026-11-01T10:00:00+05:30")
    put(vault, "AI/a/a.md", note(body="# A\n\nMore.\n"))
    commit(vault, "2026-12-01T10:00:00+05:30")
    clone = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", vault.as_uri(), str(clone)], check=True, capture_output=True)
    assert run(clone, out, site) == 0
    fm = front_matter(out / "AI/a/a.md")
    assert "created" not in fm and "modified" not in fm
    assert "shallow" in capsys.readouterr().out


@needs_git
def test_latest_notes_are_newest_first(vault, site, out):
    git(vault, "init", "-q")
    put(vault, "AI/old/old.md", note(body="# Older note\n"))
    commit(vault, "2026-11-01T10:00:00+05:30")
    put(vault, "AI/new/new.md", note(body="# Newer note\n"))
    commit(vault, "2026-12-01T10:00:00+05:30")
    assert run(vault, out, site) == 0
    text = (out / "index.md").read_text()
    assert text.index("Newer note") < text.index("Older note")


# ---------------------------------------------------------------- context box (M0.G10.S3)
def test_opening_lines_become_a_context_box(vault, out):
    put(vault, "AI/pub/pub.md", note())
    put(vault, "AI/secret/secret.md", note("false"))
    put(vault, "AI/a/a.md", note(body=(
        "# A\n\nDemonstrated in: no code\nSystem context: [[pub]] · Next: [[secret]]\n\n## Problem\n\nText.\n")))
    assert run(vault, out) == 0
    text = (out / "AI/a/a.md").read_text()
    assert ("> [!context]\n> **Demonstrated in:** no code\n>\n"
            "> **System context:** [[AI/pub/pub|pub]] · Next: secret\n") in text
    assert "## Problem\n\nText." in text


def test_template_placeholder_lines_are_dropped(vault, out):
    put(vault, "AI/a/a.md", note(body="# A\n\nDemonstrated in: <!-- _demos/xx.py, or leave blank -->\n## Problem\n\nText.\n"))
    assert run(vault, out) == 0
    text = (out / "AI/a/a.md").read_text()
    assert "Demonstrated in" not in text and "[!context]" not in text
    assert "## Problem\n\nText." in text


def test_context_box_ends_at_a_heading(vault, out):
    put(vault, "AI/a/a.md", note(body="# A\n\nRoadmap: start here\n## Problem\n\nText.\n"))
    assert run(vault, out) == 0
    assert "> [!context]\n> **Roadmap:** start here\n\n## Problem" in (out / "AI/a/a.md").read_text()


@pytest.mark.parametrize("body", [
    "# A\n\nThis is a sentence: with a colon.\n\nMore.\n",            # not a template label
    "# A\n\nRoadmap: start here\nand this line is ordinary text.\n",   # the paragraph goes on
    "# A\n\nIntro first.\n\nRoadmap: later in the note.\n",            # not at the top
])
def test_ordinary_text_is_left_alone(vault, out, body):
    put(vault, "AI/a/a.md", note(body=body))
    assert run(vault, out) == 0
    text = (out / "AI/a/a.md").read_text()
    assert "[!context]" not in text and body.split("\n\n", 1)[1].rstrip() in text


# ---------------------------------------------------------------- descriptions (M0.G10.S4)
LONG = ("A model can cite a page that exists but does not say what it claims, so every "
        "claim needs a quote that code can find on the page.")


def test_description_comes_from_the_first_paragraph(vault, out):
    body = ("# A\n\nDemonstrated in: no code\n\n## Problem\n\n"
            "The [[pub|first]] check uses `quote_on_page`, **plain** matching and snake_case_names. "
            "Then it compares numbers by value. Third sentence.\n")
    put(vault, "AI/pub/pub.md", note())
    put(vault, "AI/a/a.md", note(body=body))
    assert run(vault, out) == 0
    assert front_matter(out / "AI/a/a.md")["description"] == (
        "The first check uses quote_on_page, plain matching and snake_case_names. "
        "Then it compares numbers by value.")


def test_description_written_in_the_note_wins(vault, out):
    put(vault, "AI/a/a.md", note(extra="description: My own words.\n", body=f"# A\n\n{LONG}\n"))
    assert run(vault, out) == 0
    assert front_matter(out / "AI/a/a.md")["description"] == "My own words."


def test_long_description_is_cut_at_a_word(vault, out):
    put(vault, "AI/a/a.md", note(body="# A\n\n" + "word " * 80 + "end.\n"))
    assert run(vault, out) == 0
    d = front_matter(out / "AI/a/a.md")["description"]
    assert d.endswith("…") and len(d) <= ex.DESCRIPTION_LIMIT + 1 and "  " not in d


def test_no_prose_means_no_description(vault, out):
    put(vault, "AI/a/a.md", note(body="# A\n\n- a list only\n- nothing else\n"))
    assert run(vault, out) == 0
    assert "description" not in front_matter(out / "AI/a/a.md")


# ---------------------------------------------------------------- gate pages (M0.G10.S4)
def test_gate_page_has_card_rows_and_other_gates(vault, site, out):
    put(vault, "AI/a/a.md", note(body=f"# Agent A\n\n{LONG}\n"))
    assert run(vault, out, site) == 0
    page = (out / "domains/agentic_ai.md").read_text()
    assert '<div class="my-gate" data-gate="north">' in page
    assert '<p class="my-gate-label">North gate</p>' in page and "Agents that check their own work." in page
    assert "<span>Notes <b>001</b></span><span>Concepts <b>001</b></span>" in page
    assert 'class="my-emblem"' in page and "\n\n" not in page.split("<div class=\"my-gate\"")[1].split("</div></div>")[0]
    assert "#reliability" in page.split("## Notes")[0]
    assert ("1. [[AI/a/a|Agent A]]\n\n   Concept · Growing · #reliability\n\n   A model can cite a page") in page
    assert "## Other gates\n\n- [[domains/embedded_systems|Embedded Systems]]\n\n  West gate · First notes soon" in page


def test_generated_pages_hide_the_properties_chips(vault, site, out):
    put(vault, "AI/a/a.md", note())
    assert run(vault, out, site) == 0
    for rel in ("index.md", "graph.md", "domains/agentic_ai.md"):
        assert front_matter(out / rel)["quartz-properties"] is False


def test_row_text_cannot_turn_into_markup(vault, site, out):
    put(vault, "AI/a/a.md", note(body="# A\n\nIt costs $5 per [run] and #notatag uses x<y and a*b*c in every single long sentence here.\n"))
    assert run(vault, out, site) == 0
    page = (out / "domains/agentic_ai.md").read_text()
    assert r"It costs \$5 per \[run\] and \#notatag uses x\<y and a\*b\*c" in page


def test_missing_emblem_still_makes_the_page(vault, site, out, tmp_path, capsys):
    put(vault, "AI/a/a.md", note())
    empty = tmp_path / "no_emblems"
    empty.mkdir()
    assert run(vault, out, site, "--emblems", str(empty)) == 0
    page = (out / "domains/agentic_ai.md").read_text()
    assert '<div class="my-gate"' in page and "my-emblem" not in page
    assert "no emblem north.svg" in capsys.readouterr().out


# ---------------------------------------------------------------- home page and Graph page (M0.G10.S5)
def test_home_page_is_four_one_line_sections(vault, site, out):
    put(vault, "AI/a/a.md", note())
    assert run(vault, out, site) == 0
    parts = blocks(out / "index.md")
    assert [b.split('"')[1] for b in parts] == ["my-home my-hero", "my-home my-ways", "my-home my-latest", "my-home my-pipeline"]
    assert all("\n" not in b and b.endswith("</div></section>") for b in parts)


def test_hero_shows_the_name_word_and_live_counts(vault, site, out):
    git(vault, "init", "-q")
    put(vault, "AI/a/a.md", note())
    commit(vault, "2026-12-16T10:00:00+05:30")
    assert run(vault, out, site) == 0
    hero = section(out / "index.md", "hero")
    assert '<p class="my-eyebrow">A knowledge instrument</p><h1 class="my-wordmark"><span>Madis</span><span>Yantra</span></h1>' in hero
    assert '<span class="my-sa" lang="sa"><span class="my-sr">यन्त्र</span><svg class="my-emblem my-sa-art"' in hero
    assert '<p class="my-gloss">yantra: an instrument.</p>' in hero and "my-tagline" not in hero
    assert '<a class="my-btn my-btn-signal" href="graph" data-no-popover="true">Enter the graph<svg' in hero
    assert '<a class="my-btn" href="#latest" data-no-popover="true">Read the latest notes</a>' in hero
    assert ("<span>Notes <b>001</b></span><span>Domains <b>02</b></span>"
            '<span class="my-live">Updated <b>2026-12-16</b></span>') in hero


def test_yantra_lights_only_gates_with_notes(vault, site, out):
    put(vault, "AI/a/a.md", note())
    assert run(vault, out, site) == 0
    hero = section(out / "index.md", "hero")
    assert '<div class="my-yantra" data-live="north">' in hero
    assert '<a class="my-pill" data-gate="west" href="domains/embedded_systems" data-no-popover="true">' in hero
    assert '<a class="my-pill is-live" data-gate="north" href="domains/agentic_ai" data-no-popover="true">' in hero
    assert '<a class="my-pill my-pill-center is-live" href="graph" data-no-popover="true">' in hero
    assert hero.index("my-pill-center") < hero.index('<svg class="my-emblem my-yantra-art"')  # pills come before the art


def test_tagline_shows_once_it_is_set(vault, site, out):
    site.write_text(site.read_text(encoding="utf-8").replace('tagline: ""', "tagline: Notes that compile."), encoding="utf-8")
    put(vault, "AI/a/a.md", note())
    assert run(vault, out, site) == 0
    assert '<p class="my-tagline">Notes that compile.</p>' in section(out / "index.md", "hero")


def test_ways_has_the_graph_then_every_domain_in_schema_order(vault, site, out):
    put(vault, "AI/a/a.md", note())
    put(vault, "AI/b/b.md", note(body="# B\n"))
    assert run(vault, out, site) == 0
    ways = section(out / "index.md", "ways")
    assert ways.index("my-way-center") < ways.index('data-gate="west"') < ways.index('data-gate="north"')
    assert '<span class="my-card-label">Center · bindu</span><span class="my-card-count">002 notes</span>' in ways
    assert '<span class="my-card-label">North gate</span>' in ways and "002 notes</span></a>" in ways
    assert "Microcontrollers and the C beneath them." in ways


def test_latest_cards_carry_the_note_facts(vault, site, out):
    put(vault, "AI/a/a.md", note(type_="lesson", body=f"# Agent A\n\n{LONG}\n"))
    assert run(vault, out, site) == 0
    latest = section(out / "index.md", "latest")
    card = latest.split('<a class="my-card my-note" href="AI/a/a.md" data-no-popover="true">')[1].split("</a>")[0]
    assert '<span class="my-note-domain"><span class="my-dot"></span>Agentic AI</span><span>Lesson</span>' in card
    assert '<span class="my-card-title">Agent A</span><span class="my-card-text">A model can cite a page' in card
    assert '<span class="my-status" data-status="growing">Growing</span><span class="my-note-tags">#reliability</span>' in card
    assert '<a class="my-more" href="graph" data-no-popover="true">See every note in the graph' in latest


def test_latest_is_capped_and_says_soon_when_empty(vault, site, out):
    assert run(vault, out, site) == 0
    assert '<p class="my-lead">First notes soon.</p>' in section(out / "index.md", "latest")
    for i in range(ex.LATEST_COUNT + 2):
        put(vault, f"AI/n{i}/n{i}.md", note(body=f"# Note {i}\n"))
    assert run(vault, out, site) == 0
    assert section(out / "index.md", "latest").count('class="my-card my-note"') == ex.LATEST_COUNT


def test_pipeline_steps_come_from_the_copy(vault, site, out):
    assert run(vault, out, site) == 0
    pipe = section(out / "index.md", "pipeline")
    assert '<h2>Written in private.</h2><p class="my-lead">Nothing leaves unless it is marked.</p>' in pipe
    assert ('<li><span class="my-step-label">01 · Write</span><span class="my-step-title">Private vault</span>' in pipe
            and '<li class="is-gate"><span class="my-step-label">02 · Gate</span><span class="my-step-title">publish: true</span>' in pipe)
    assert '<b class="my-node" style="left:0%"></b><b class="is-gate" style="left:100%"></b>' in pipe


def test_home_text_cannot_turn_into_markup(vault, site, out):
    put(vault, "AI/a/a.md", note(body='# See [[secret]] & %%hidden%% <b>"x"</b>\n'))
    assert run(vault, out, site) == 0
    title = section(out / "index.md", "latest").split('<span class="my-card-title">')[1].split("</span>")[0]
    assert title == "See &#91;&#91;secret&#93;&#93; &amp; &#37;&#37;hidden&#37;&#37; &lt;b&gt;&quot;x&quot;&lt;/b&gt;"


def test_missing_home_art_still_makes_the_page(vault, site, out, tmp_path, capsys):
    put(vault, "AI/a/a.md", note())
    empty = tmp_path / "no_art"
    empty.mkdir()
    assert run(vault, out, site, "--emblems", str(empty)) == 0
    hero = section(out / "index.md", "hero")
    assert "my-yantra" not in hero and '<span class="my-sa my-sa-text" lang="sa">यन्त्र</span>' in hero
    printed = capsys.readouterr().out
    assert "no yantra.svg" in printed and "no yantra_sa.svg" in printed


def test_malformed_pipeline_copy_is_refused(vault, site, out, capsys):
    site.write_text(site.read_text(encoding="utf-8").replace("    steps:\n", "    steps: not a list\n    old_steps:\n"),
                    encoding="utf-8")
    assert run(vault, out, site) == 2
    assert "home.pipeline" in capsys.readouterr().err


# ---------------------------------------------------------------- Graph page, Gates page, unlisted (M0.G10.S6)
LABELS = {"embedded_systems": "Embedded Systems", "aiml": "AIML", "edge_ai": "Edge AI", "agentic_ai": "Agentic AI"}
MAP_COPY = {"home": {"title": "MadisYantra"},
            "domains": {"embedded_systems": {"gate": "west"}, "aiml": {"gate": "east"},
                        "edge_ai": {"gate": "south"}, "agentic_ai": {"gate": "north"}}}


def info(rel, domains=("agentic_ai",), tags=(), links=(), title=None):
    return ex.NoteInfo(rel=rel, title=title or Path(rel).stem.upper(), type="concept", status="seedling",
                       domains=list(domains), lesson=None, modified=None, tags=list(tags), links=list(links))


def where(nodes, node_id):
    n = next(n for n in nodes if n.id == node_id)
    return round(n.x, 1), round(n.y, 1)


def test_generated_pages_are_unlisted_and_notes_are_not(vault, site, out):
    put(vault, "AI/a/a.md", note())
    assert run(vault, out, site) == 0
    for rel in ("index.md", "graph.md", "domains/index.md", "domains/agentic_ai.md", "domains/embedded_systems.md"):
        assert front_matter(out / rel)["unlisted"] is True, rel
    assert "unlisted" not in front_matter(out / "AI/a/a.md")


def test_gates_page_shows_the_gate_cards(vault, site, out):
    put(vault, "AI/a/a.md", note())
    assert run(vault, out, site) == 0
    fm = front_matter(out / "domains/index.md")
    assert fm["title"] == "Gates" and fm["publish"] is True
    ways = section(out / "domains/index.md", "ways")
    assert 'data-gate="west" href="domains/embedded_systems"' in ways and "my-way-center" in ways
    assert '<p class="my-eyebrow">Five ways in</p><h1>Gates</h1>' in ways  # the page's own heading


def test_resolve_note_is_unique_or_none():
    linker = ex.Linker(["AI/a/a.md", "Other/a/a.md", "AI/b/b.md"], [])
    assert linker.resolve_note("b") == "AI/b/b.md"
    assert linker.resolve_note("AI/a/a") == "AI/a/a.md" and linker.resolve_note("Other/a/a.md") == "Other/a/a.md"
    assert linker.resolve_note("a") is None  # two notes named a: ambiguous
    assert linker.resolve_note("missing") is None


def test_hubs_sit_at_their_gates_and_notes_fan_out_in_their_quarter():
    notes = [info("AI/a/a.md"), info("AI/b/b.md"), info("AI/c/c.md"), info("ML/m/m.md", domains=["aiml"])]
    nodes, edges = ex.orbit_map(LABELS, MAP_COPY, notes)
    assert [n.id for n in nodes if n.kind == "hub"] == ["h-west", "h-east", "h-south", "h-north"]  # schema order
    assert where(nodes, "h-north") == (0, -170) and where(nodes, "h-west") == (-170, 0)
    north = [n for n in nodes if n.kind == "note" and n.gates == ["north"]]
    assert [n.label for n in north] == ["A", "B", "C"]  # reading order, left to right
    assert [(round(n.x, 1), round(n.y, 1)) for n in north] == [(-150, -259.8), (0, -300), (150, -259.8)]
    m = next(n for n in nodes if n.label == "M")
    assert (round(m.x, 1), round(m.y, 1)) == (300, 0)  # a lone note sits on its gate's axis
    empty = {n.id: n.count for n in nodes if n.kind == "hub"}
    assert empty == {"h-west": 0, "h-east": 1, "h-south": 0, "h-north": 3}
    assert sum(1 for e in edges if e.kind == "spoke") == 4  # every hub hangs from the centre, empty or not


def test_a_full_ring_wraps_outward():
    notes = [info(f"AI/n{i}/n{i}.md", title=f"N{i}") for i in range(8)]
    nodes, _ = ex.orbit_map(LABELS, MAP_COPY, notes)
    radii = [round(math.hypot(n.x, n.y)) for n in nodes if n.kind == "note"]
    assert radii == [300] * 7 + [405]


def test_two_domains_two_hubs_and_loose_notes_hang_from_the_centre():
    notes = [info("X/both/both.md", domains=["agentic_ai", "aiml"]), info("X/free/free.md", domains=[])]
    nodes, edges = ex.orbit_map(LABELS, MAP_COPY, notes)
    both = next(n for n in nodes if n.label == "BOTH")
    assert both.gates == ["north", "east"] and round(math.degrees(math.atan2(both.y, both.x))) == -90
    assert {(e.a, e.b) for e in edges if e.kind == "member" and both.id in (e.a, e.b)} == {("h-north", both.id), ("h-east", both.id)}
    free = next(n for n in nodes if n.label == "FREE")
    assert free.gates == [] and (round(free.x, 1), round(free.y, 1)) == (212.1, -212.1)
    assert ("c", free.id) in {(e.a, e.b) for e in edges}


def test_links_join_published_notes_once_and_tags_sit_beyond_them():
    notes = [info("AI/a/a.md", tags=["core"], links=["AI/b/b.md"]), info("AI/b/b.md", tags=["core", "x"], links=["AI/a/a.md"]),
             info("AI/c/c.md", tags=["x"])]
    nodes, edges = ex.orbit_map(LABELS, MAP_COPY, notes)
    assert [(e.a, e.b) for e in edges if e.kind == "link"] == [("n1", "n2")]  # a->b and b->a are one line
    tags = {n.label: n for n in nodes if n.kind == "tag"}
    assert set(tags) == {"#core", "#x"} and tags["#core"].href == "tags/core"
    assert all(math.hypot(t.x, t.y) >= 410 for t in tags.values())
    assert sorted((e.a, e.b) for e in edges if e.kind == "tag") == [("n1", "t1"), ("n2", "t1"), ("n2", "t2"), ("n3", "t2")]
    assert ex.orbit_map(LABELS, MAP_COPY, notes)[0] == nodes  # the same notes always give the same map


def test_tags_on_one_spot_are_pushed_apart():
    nodes, _ = ex.orbit_map(LABELS, MAP_COPY, [info("AI/a/a.md", tags=["p", "q"])])
    p, q = (n for n in nodes if n.kind == "tag")
    assert math.hypot(p.x - q.x, p.y - q.y) >= 70


def test_map_shows_only_published_notes(vault, site, out):
    put(vault, "AI/a/a.md", note(body="# Alpha\n\nSee [[b]], [[secret]] and [beta](../b/b.md).\n"))
    put(vault, "AI/b/b.md", note(body="# Beta\n\nBack to [[a|Alpha]].\n"))
    put(vault, "AI/secret/secret.md", note("false", body="# Secret Plan\n"))
    assert run(vault, out, site) == 0
    page = (out / "graph.md").read_text(encoding="utf-8")
    assert page.count('class="my-e is-link"') == 1 and 'data-ends="n1 n2"' in page
    assert '<g class="my-e is-spoke is-empty" data-ends="c h-west"' in page  # no light runs to an empty gate
    assert page.count('class="my-e-pulse"') == 4  # 1 live spoke, 2 members, 1 link; never on tag lines
    assert "Secret Plan" not in page and "AI/secret" not in page  # no node, line or title for an unpublished note


def test_graph_page_has_panel_map_hover_rules_and_list(vault, site, out):
    put(vault, "AI/a/a.md", note(body="# Alphabet: the long name\n\nSee [[b]].\n"))
    put(vault, "AI/b/b.md", note(body="# Beta\n"))
    assert run(vault, out, site) == 0
    parts = blocks(out / "graph.md")
    assert [b[:12] for b in parts] == ["<style>.my-g", '<section cla', '<section cla']
    assert all("\n" not in b for b in parts)
    panel = section(out / "graph.md", "graph")
    assert ('<input type="radio" name="my-gf" id="my-gf-all" checked><label for="my-gf-all">All<b>002</b></label>'
            '<input type="radio" name="my-gf" id="my-gf-west"><label for="my-gf-west">') in panel
    assert '<label for="my-gf-north" class="is-live"><span class="my-dot"></span>Agentic AI<b>002</b></label>' in panel
    assert '<input type="checkbox" id="my-gt" checked>' in panel
    assert "Nodes <b>6</b> · Links <b>7</b>" in panel  # centre, 2 hubs, 2 notes, 1 tag; 2 spokes, 2 members, 1 link, 2 tags
    assert ('<a class="my-gn is-note" data-node="n1" data-gates="north" data-status="growing" href="AI/a/a.md"'
            ' style="left:') in panel and 'aria-label="Alphabet: the long name"' in panel
    assert '<span class="my-gn-label">Alphabet</span>' in panel  # the map label stops at the colon
    assert '<a class="my-gn is-hub is-empty" data-node="h-west" data-gates="west" href="domains/embedded_systems"' in panel
    assert "<small>awaiting first note</small>" in panel and '<a class="my-gn is-center" data-node="c" href="./"' in panel
    assert '<div class="my-peek" data-node="n1" data-place=' in panel and "Alphabet: the long name</span>" in panel
    style = parts[0]
    assert '.my-graph .my-map:has([data-node="n1"]:is(:hover,:focus-visible)) .my-e[data-ends~="n1"]' in style
    assert ':is([data-node="h-north"],[data-node="n1"],[data-node="n2"],[data-node="t1"]){opacity:1}' in style
    listing = section(out / "graph.md", "graph-list")
    assert "<h2>Every note, by gate</h2>" in listing
    assert '<li><a href="AI/a/a.md">Alphabet: the long name</a><span>Concept · Growing</span></li>' in listing
    assert 'data-gate="west"' in listing and "First notes soon" in listing


def test_no_generated_page_holds_an_obsidian_comment_marker(vault, site, out):
    put(vault, "AI/a/a.md", note(body="# 50%% done\n"))
    assert run(vault, out, site) == 0
    for rel in ("index.md", "graph.md", "domains/index.md", "domains/agentic_ai.md"):
        assert "%%" not in (out / rel).read_text(encoding="utf-8"), rel


def test_links_to_published_notes_get_their_full_path(vault, out):
    # A note named like a generated page (domains/agentic_ai.md) must still be the link target.
    put(vault, "AI/Agentic_AI/Agentic_AI.md", note())
    put(vault, "AI/a/a.md", note(body=(
        "# A\n\nRoadmap: [[Agentic_AI]]\n\n"
        "Read [[agentic_ai#Domain tracks|the tracks]] and [[AI/Agentic_AI/Agentic_AI]].\n\n"
        "| Lesson | Note |\n|---|---|\n| 1 | [[Agentic_AI\\|roadmap]] and [[Agentic_AI]] |\n"
    )))
    assert run(vault, out) == 0
    text = (out / "AI/a/a.md").read_text()
    assert "> **Roadmap:** [[AI/Agentic_AI/Agentic_AI|Agentic_AI]]" in text
    assert "[[AI/Agentic_AI/Agentic_AI#Domain tracks|the tracks]]" in text
    assert "[[AI/Agentic_AI/Agentic_AI|AI/Agentic_AI/Agentic_AI]]" in text
    assert "| 1 | [[AI/Agentic_AI/Agentic_AI\\|roadmap]] and [[AI/Agentic_AI/Agentic_AI\\|Agentic_AI]] |" in text


def test_ambiguous_note_names_are_left_alone(vault, out):
    put(vault, "AI/x/setup.md", note())
    put(vault, "Languages/y/setup.md", note())
    put(vault, "AI/a/a.md", note(body="# A\n\nSee [[setup]].\n"))
    assert run(vault, out) == 0
    assert "See [[setup]]." in (out / "AI/a/a.md").read_text()
