"""Generic DOCX post-assembly helpers."""

from __future__ import annotations

import base64
from pathlib import Path

import docx
import pytest

from compliance.lib.docx_post_assembly import (
    apply_section_narratives,
    expand_repeated_table,
    fill_table_if_present,
    insert_inline_figure,
    render_mermaid_png,
)
from compliance.lib.named_table_fill import NamedTableSpec

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
HEADER = ("Service Element", "Response")


def _service_doc(path: Path, rows: int = 2) -> None:
    document = docx.Document()
    document.add_paragraph("Intro")
    table = document.add_table(rows=1 + rows, cols=2)
    table.rows[0].cells[0].text, table.rows[0].cells[1].text = HEADER
    for i in range(rows):
        table.rows[i + 1].cells[0].text = f"Field {i}"
    document.add_paragraph("Closing heading")
    document.save(path)


def test_expand_repeated_table_creates_one_table_per_instance(tmp_path):
    path = tmp_path / "d.docx"
    _service_doc(path)
    assert expand_repeated_table(
        path,
        header=HEADER,
        instances=[["a1", "a2"], ["b1", "b2"], ["c1", "c2"]],
        caption_for=lambda i, v: f"Service {v[0]}",
    )
    document = docx.Document(path)
    assert [t.rows[1].cells[1].text for t in document.tables] == ["a1", "b1", "c1"]
    assert [t.rows[2].cells[1].text for t in document.tables] == ["a2", "b2", "c2"]
    texts = [p.text for p in document.paragraphs]
    assert "Service a1" in texts and "Service b1" in texts
    assert "Service c1" not in texts


def test_expand_repeated_table_is_noop_for_single_or_ambiguous(tmp_path):
    path = tmp_path / "d.docx"
    _service_doc(path)
    before = path.read_bytes()
    assert not expand_repeated_table(
        path, header=HEADER, instances=[["a", "b"]], caption_for=lambda *_: ""
    )
    assert not expand_repeated_table(
        path,
        header=("Other",),
        instances=[["a", "b"], ["c", "d"]],
        caption_for=lambda *_: "",
    )
    assert path.read_bytes() == before


def test_expand_repeated_table_rejects_row_count_mismatch(tmp_path):
    path = tmp_path / "d.docx"
    _service_doc(path)
    with pytest.raises(ValueError):
        expand_repeated_table(
            path, header=HEADER, instances=[["a"], ["b"]], caption_for=lambda *_: ""
        )


def test_apply_section_narratives_skips_absent_headings(tmp_path):
    path = tmp_path / "d.docx"
    _service_doc(path)
    manifest: dict = {}
    apply_section_narratives(
        path,
        {"one": "Narrative one", "two": "Narrative two"},
        [
            ("one", "Closing heading"),
            ("two", "Missing heading"),
            ("three", "Closing heading"),
        ],
        manifest,
    )
    assert [m["anchor"] for m in manifest["anchored_content"]] == ["one"]
    assert manifest["anchored_content"][0]["matched"] is True
    texts = [p.text for p in docx.Document(path).paragraphs]
    assert texts.index("Narrative one") == texts.index("Closing heading") - 1


def test_fill_table_if_present(tmp_path):
    path = tmp_path / "d.docx"
    document = docx.Document()
    table = document.add_table(rows=2, cols=2)
    table.rows[0].cells[0].text, table.rows[0].cells[1].text = "Name", "Role"
    table.rows[1].cells[0].text = "[x]"
    document.save(path)
    spec = NamedTableSpec(name="t", headers=("Name", "Role"), columns=("name", "role"))
    missing = NamedTableSpec(name="m", headers=("Nope", "Nada"), columns=("a", "b"))
    assert fill_table_if_present(path, spec, [{"name": "N", "role": "R"}])
    assert not fill_table_if_present(path, missing, [{"a": "1", "b": "2"}])
    assert docx.Document(path).tables[0].rows[1].cells[0].text == "N"


def test_insert_inline_figure_places_caption_then_picture(tmp_path):
    path, image = tmp_path / "d.docx", tmp_path / "i.png"
    image.write_bytes(PNG)
    _service_doc(path)
    result = insert_inline_figure(
        path,
        name="fig",
        insert_after="figure_anchor",
        after_anchor_text="Intro",
        caption="Figure 1. Example",
        alt_text="An example",
        image_path=image,
    )
    assert result["caption"] == "Figure 1. Example"
    document = docx.Document(path)
    texts = [p.text for p in document.paragraphs]
    assert texts[:2] == ["Intro", "Figure 1. Example"]
    assert len(document.inline_shapes) == 1
    assert document.paragraphs[2]._p.xpath(".//wp:docPr/@descr") == ["An example"]


def test_render_mermaid_png_fails_closed_on_missing_inputs(tmp_path):
    engine = tmp_path / "engine.cjs"
    with pytest.raises(FileNotFoundError):
        render_mermaid_png(
            tmp_path / "x.mmd", tmp_path / "o.png", title="t", engine=engine
        )
    source = tmp_path / "x.mmd"
    source.write_text("graph TD; A-->B", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        render_mermaid_png(source, tmp_path / "o.png", title="t", engine=engine)


def test_render_mermaid_png_requires_exactly_one_png(tmp_path, monkeypatch):
    source, engine = tmp_path / "x.mmd", tmp_path / "engine.cjs"
    source.write_text("graph TD; A-->B", encoding="utf-8")
    engine.write_text("module.exports = {}", encoding="utf-8")
    import subprocess

    def fake_run(command, check):
        stem = Path(command[command.index("--output") + 1])
        for suffix in (".001", ".002"):
            Path(str(stem) + suffix).write_bytes(PNG)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ValueError, match="expected one"):
        render_mermaid_png(source, tmp_path / "o.png", title="t", engine=engine)


def test_render_mermaid_png_copies_single_page(tmp_path, monkeypatch):
    source, engine = tmp_path / "x.mmd", tmp_path / "engine.cjs"
    source.write_text("graph TD; A-->B", encoding="utf-8")
    engine.write_text("module.exports = {}", encoding="utf-8")
    import subprocess

    def fake_run(command, check):
        Path(command[command.index("--output") + 1] + ".001").write_bytes(PNG)

    monkeypatch.setattr(subprocess, "run", fake_run)
    out = tmp_path / "sub" / "o.png"
    assert (
        render_mermaid_png(source, out, title="t", engine=engine)["renderer"]
        == "marp-mermaid"
    )
    assert out.read_bytes() == PNG
