"""FastDocxTemplate must produce the same package as stock DocxTemplate."""

from __future__ import annotations

import zipfile
from pathlib import Path
from xml.etree.ElementTree import canonicalize

import docx
from docxtpl import DocxTemplate

from compliance.lib.docxtpl_fast import FastDocxTemplate

_CONTEXT = {"owner": "A & B", "a": "x<y", "multi": "line one\nline two"}


def _template(path: Path) -> Path:
    document = docx.Document()
    document.add_paragraph("Owner {{ owner }}")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "{{ a }}"
    table.cell(0, 1).text = "static"
    document.add_paragraph("{{ multi }}")
    section = document.sections[0]
    section.header.paragraphs[0].text = "Header {{ owner }}"
    document.save(path)
    return path


def _render(cls, template: Path, out: Path) -> None:
    tpl = cls(str(template))
    tpl.render(_CONTEXT, autoescape=True)
    tpl.save(str(out))


def _parts(path: Path) -> dict[str, str]:
    with zipfile.ZipFile(path) as z:
        return {
            name: (
                canonicalize(z.read(name).decode("utf-8"))
                if name.endswith((".xml", ".rels"))
                else z.read(name).hex()
            )
            for name in z.namelist()
            if not name.endswith("/")
        }


def test_fast_template_matches_stock(tmp_path):
    template = _template(tmp_path / "t.docx")
    stock, fast = tmp_path / "stock.docx", tmp_path / "fast.docx"
    _render(DocxTemplate, template, stock)
    _render(FastDocxTemplate, template, fast)

    assert _parts(stock) == _parts(fast)
    reopened = docx.Document(str(fast))
    assert len(reopened.tables) == 1
    assert "A & B" in reopened.paragraphs[0].text
    assert "A & B" in reopened.sections[0].header.paragraphs[0].text


def test_fast_template_renders_body_edits_visible_to_python_docx(tmp_path):
    template = _template(tmp_path / "t.docx")
    tpl = FastDocxTemplate(str(template))
    tpl.render(_CONTEXT, autoescape=True)
    # The python-docx proxy must see the new body, not a stale cached one.
    assert tpl.docx.paragraphs[0].text == "Owner A & B"
    assert tpl.docx.tables[0].cell(0, 0).text == "x<y"


def test_fast_template_invalidates_precached_body_proxy(tmp_path):
    from jinja2 import Environment

    template = _template(tmp_path / "t.docx")
    tpl = FastDocxTemplate(str(template))
    tpl.render_init()
    assert tpl.docx.paragraphs[0].text == "Owner {{ owner }}"
    xml_src = tpl.build_xml(_CONTEXT, Environment(autoescape=True))
    tree = tpl.fix_tables(xml_src)
    tpl.map_tree(tree)
    assert tpl.docx.paragraphs[0].text == "Owner A & B"
    assert tpl.docx.tables[0].cell(0, 0).text == "x<y"
