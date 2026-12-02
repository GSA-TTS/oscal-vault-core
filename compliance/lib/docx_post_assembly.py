"""Generic DOCX post-assembly helpers: repeated tables, narratives, figures, Mermaid.

These operate on an already-assembled document and carry no system-specific
content. Callers supply headings, captions, row values, and file paths.
"""

from __future__ import annotations

import copy
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from docx import Document
from docx.shared import Inches
from docx.table import Table

from compliance.lib.anchored_content import find_or_anchor_paragraph
from compliance.lib.control_table_anchors import find_control_tables
from compliance.lib.control_table_fill import _match_key
from compliance.lib.docx_chapter_tables import _fill_section_narrative
from compliance.lib.named_table_fill import NamedTableSpec, fill_named_table

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _header(table: Any) -> tuple[str, ...]:
    return (
        tuple(cell.text.strip() for cell in table.rows[0].cells) if table.rows else ()
    )


def expand_repeated_table(
    document_path: Path,
    *,
    header: Sequence[str],
    instances: Sequence[Sequence[str]],
    caption_for: Any,
) -> bool:
    """Render one copy of a uniquely-headed two-column table per instance.

    ``instances`` holds the response-column values for each copy, in order of
    the table's data rows. ``caption_for(index, values)`` returns the caption
    text placed before every copy except the original, which is reused last.
    Returns ``False`` without modifying the file when there is nothing to
    expand or the header is not unique in the document.
    """
    if len(instances) <= 1:
        return False
    document = Document(document_path)
    matches = [t for t in document.tables if _header(t) == tuple(header)]
    if len(matches) != 1:
        return False
    anchor = matches[0]._tbl
    for index, values in enumerate(instances):
        last = index == len(instances) - 1
        target = anchor if last else copy.deepcopy(anchor)
        if not last:
            anchor.addprevious(target)
            caption = document.add_paragraph(str(caption_for(index, values)))
            target.addprevious(caption._p)
        table = Table(target, document)
        for row, value in zip(table.rows[1:], values, strict=True):
            row.cells[-1].text = str(value)
    document.save(document_path)
    return True


def apply_section_narratives(
    document_path: Path,
    narratives: dict[str, Any],
    specs: Sequence[tuple[str, str]],
    manifest: dict[str, Any],
) -> None:
    """Insert each narrative before its heading, skipping absent headings.

    ``specs`` is ``(anchor_name, before_heading)`` pairs. Results are appended
    to ``manifest["anchored_content"]``.
    """
    anchored = manifest.setdefault("anchored_content", [])
    for anchor, heading in specs:
        value = narratives.get(anchor)
        if not value:
            continue
        if not any(
            p.text.strip() == heading for p in Document(document_path).paragraphs
        ):
            continue
        anchored.append(
            _fill_section_narrative(
                document_path,
                anchor=anchor,
                before_heading=heading,
                value=str(value),
                output=document_path,
            )
        )


def fill_table_if_present(
    document_path: Path, spec: NamedTableSpec, rows: list[dict[str, str]]
) -> bool:
    """Fill a named table only when its header row exists in the document."""
    present = any(
        _header(t) == tuple(spec.headers) for t in Document(document_path).tables
    )
    if present:
        fill_named_table(document_path, spec, rows, document_path)
    return present


def refresh_control_table_indices(
    document_path: Path, manifest: dict[str, Any]
) -> None:
    """Re-point manifest control targets at current table indices after inserts."""
    from fismatic.parser import normalize_control_id

    anchors: dict[str, list[dict[str, Any]]] = {}
    for anchor in find_control_tables(Document(document_path)):
        key = _match_key(normalize_control_id(anchor.control_id))
        if key:
            anchors.setdefault(key, []).append(
                {
                    "table_index": anchor.table_index,
                    "raw_control_id": anchor.control_id,
                    "normalized_control_id": key,
                }
            )
    for control in manifest.get("controls") or []:
        key = control.get("normalized_control_id")
        if key and key in anchors:
            control["target_tables"] = anchors[key]


def insert_inline_figure(
    document_path: Path,
    *,
    name: str,
    insert_after: str,
    after_anchor_text: str,
    caption: str,
    alt_text: str,
    image_path: Path,
    width_inches: float = 6.5,
) -> dict[str, Any]:
    """Insert a captioned picture directly after an anchored paragraph."""
    document = Document(document_path)
    anchor = find_or_anchor_paragraph(document, insert_after, after_anchor_text)
    caption_paragraph = document.add_paragraph(caption)
    if "Caption" in [style.name for style in document.styles]:
        caption_paragraph.style = "Caption"
    picture = document.add_paragraph()
    inline = (
        picture.add_run()
        .add_picture(str(image_path), width=Inches(width_inches))
        ._inline
    )
    inline.docPr.set("descr", alt_text)
    anchor._p.addnext(caption_paragraph._p)
    caption_paragraph._p.addnext(picture._p)
    document.save(document_path)
    return {
        "name": name,
        "insert_after": insert_after,
        "caption": caption,
        "alt_text": alt_text,
    }


def render_mermaid_png(
    source: Path,
    output: Path,
    *,
    title: str,
    engine: Path,
    marp_command: str = "npm",
) -> dict[str, str]:
    """Rasterize a Mermaid source to PNG through a caller-pinned Marp engine.

    ``engine`` is the Marp engine module that bundles Mermaid; the caller owns
    pinning it. The render runs in a temporary directory beside ``output`` and
    must yield exactly one PNG page.
    """
    if not source.is_file():
        raise FileNotFoundError(f"Mermaid source is missing: {source}")
    if not engine.is_file():
        raise FileNotFoundError(f"Marp Mermaid engine is missing: {engine}")
    output.parent.mkdir(parents=True, exist_ok=True)
    slide = "\n".join(
        [
            "---",
            "marp: true",
            "size: 16:9",
            "paginate: false",
            "---",
            f"# {title}",
            "",
            "```mermaid",
            source.read_text(encoding="utf-8").strip(),
            "```",
            "",
        ]
    )
    with tempfile.TemporaryDirectory(prefix="mermaid-", dir=output.parent) as tmp:
        work = Path(tmp)
        slide_path = work / "diagram.md"
        slide_path.write_text(slide, encoding="utf-8")
        subprocess.run(
            [
                marp_command,
                "exec",
                "--",
                "marp",
                str(slide_path),
                "--engine",
                str(engine),
                "--images",
                "png",
                "--image-scale",
                "2",
                "--allow-local-files",
                "--output",
                str(work / "diagram"),
            ],
            check=True,
        )
        pages = sorted(
            p
            for p in work.glob("diagram.*")
            if p != slide_path and p.read_bytes().startswith(PNG_SIGNATURE)
        )
        if len(pages) != 1:
            raise ValueError(f"Marp rendered {len(pages)} PNG pages; expected one")
        shutil.copyfile(pages[0], output)
    return {"renderer": "marp-mermaid", "title": title}
