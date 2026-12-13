"""Tests for tools/export_published.py, the export gate.

Each test builds a tiny Core_Concepts-like vault in a temporary folder and
checks exactly what reaches the output folder.
Run from the repo root:  python -m pytest tools/tests -q
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import export_published as ex  # noqa: E402


def note(publish="true", extra="", body="# Title\n\nText.\n"):
    return (
        "---\n"
        "domain: [agentic_ai]\n"
        "type: concept\n"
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
def out(tmp_path: Path) -> Path:
    return tmp_path / "build" / "content"


def put(root: Path, rel: str, text: str | bytes) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        p.write_bytes(text)
    else:
        p.write_text(text, encoding="utf-8")


def run(vault: Path, out: Path, capsys=None) -> int:
    return ex.main(["--source", str(vault), "--out", str(out)])


def exported(out: Path) -> set[str]:
    return {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file() and p.name != ex.MARKER}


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
    assert "[[pub]]" in text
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
