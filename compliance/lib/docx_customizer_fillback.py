"""Fill-back customizer: render vault controls back into a template or working-draft DOCX.

Complements :mod:`compliance.lib.docx_customizer` without modifying core
``control_table_fill`` or ``control_table_anchors`` logic.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from docx import Document
from docx.oxml.ns import qn

from compliance.lib.control_checkbox_vocab import (
    ORIGINATION_KEY_PATTERNS,
    OSCAL_ORIGINATION_TO_KEY,
    OSCAL_STATE_TO_KEY,
    STATUS_KEY_PATTERNS,
)
from compliance.lib.control_table_anchors import find_control_tables
from compliance.lib.control_table_fill import (
    _PAREN_RE,
    _find_glyph_element,
    _replace_origination_tokens,
    _set_checkbox_lines,
    _strip_glyph,
)
from compliance.lib.docx_customizer import _DESCRIBE_ROW_RE, _cell_xml_text
from compliance.lib.oscal_source import _strip_export_meta
from compliance.lib.vault import canonical_control_id

_W_T = qn("w:t")


def load_vault_controls(vault_dir: Path) -> dict[str, dict[str, Any]]:
    """Load structured control records from ``<vault>/.snapshots/current/Controls/*.json``."""
    controls_dir = vault_dir / ".snapshots" / "current" / "Controls"
    out: dict[str, dict[str, Any]] = {}
    for path in sorted(controls_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        cid = canonical_control_id(str(data.get("control_id") or path.stem))
        stmts: dict[str, str] = {}
        for sec in data.get("body_sections") or []:
            heading = str(sec.get("heading") or "").strip()
            if heading.lower().startswith("part "):
                pkey = heading.split(" ", 1)[1].strip().lower()
                cleaned = _strip_export_meta(str(sec.get("content") or "")).strip()
                if cleaned:
                    stmts[pkey] = cleaned
        inh = str(data.get("inherited_from") or "").strip()
        hyb = [
            str(x).strip() for x in (data.get("hybrid_systems") or []) if str(x).strip()
        ]
        provider = inh or (" and ".join(hyb) if hyb else "")
        out[cid] = {
            "control_id": cid,
            "implementation_status": str(data.get("implementation_status") or ""),
            "origination": list(data.get("origination") or []),
            "provider_label": provider,
            "parameters": [
                str(p.get("value") or "")
                for p in (data.get("parameters") or [])
                if isinstance(p, dict) and p.get("value")
            ],
            "statements": stmts,
        }
    return out


def _effective_origination_keys(
    cell_paragraphs: list[Any], raw_origination: list[str]
) -> set[str]:
    targets = {
        OSCAL_ORIGINATION_TO_KEY[v]
        for v in raw_origination
        if v in OSCAL_ORIGINATION_TO_KEY
    }
    if "service_provider_corporate" in targets and "inherited" not in targets:
        corp_pat = dict(ORIGINATION_KEY_PATTERNS).get("service_provider_corporate", "")
        has_corp = False
        for p in cell_paragraphs:
            if _find_glyph_element(p) is None:
                continue
            lbl = _strip_glyph("".join(t.text or "" for t in p._p.iter(_W_T))).lower()
            if "common control catalog" not in lbl and re.search(
                corp_pat, _PAREN_RE.sub("", lbl).strip(), re.I
            ):
                has_corp = True
                break
        if not has_corp:
            targets.add("inherited")
    return targets


def _write_cell_multiline(cell: Any, text: str) -> bool:
    if _cell_xml_text(cell).strip() == text.strip():
        return False
    cell.text = text
    return True


def fill_docx_from_vault(
    vault_dir: Path, template_docx: Path, output_docx: Path
) -> dict[str, Any]:
    """Render vault controls back into ``template_docx`` and write ``output_docx``."""
    controls = load_vault_controls(vault_dir)
    doc = Document(str(template_docx))
    anchors = find_control_tables(doc)
    matched = 0
    statements_written = 0
    providers_written = 0
    for anchor in anchors:
        cid = canonical_control_id(anchor.control_id)
        ctrl = controls.get(cid)
        if ctrl is None:
            continue
        matched += 1
        status_key = OSCAL_STATE_TO_KEY.get(ctrl["implementation_status"])
        _set_checkbox_lines(
            anchor.status_cell.paragraphs,
            {status_key} if status_key else set(),
            STATUS_KEY_PATTERNS,
        )
        if anchor.origination_cell is not None:
            orig_keys = _effective_origination_keys(
                anchor.origination_cell.paragraphs, ctrl["origination"]
            )
            _set_checkbox_lines(
                anchor.origination_cell.paragraphs,
                orig_keys,
                ORIGINATION_KEY_PATTERNS,
            )
            if ctrl["provider_label"]:
                _replace_origination_tokens(
                    anchor.origination_cell, ctrl["provider_label"]
                )
                providers_written += 1
        stmts = ctrl["statements"]
        if anchor.part_rows:
            for pkey, text in stmts.items():
                target = anchor.part_rows.get(pkey)
                if target is not None and text:
                    _write_cell_multiline(target, text)
                    statements_written += 1
        else:
            rows = anchor.table.rows
            desc_idx = next(
                (
                    i
                    for i, r in enumerate(rows)
                    if _DESCRIBE_ROW_RE.search(_cell_xml_text(r.cells[0]))
                ),
                None,
            )
            ans_cell = (
                rows[desc_idx + 1].cells[0]
                if desc_idx is not None and desc_idx + 1 < len(rows)
                else anchor.blank_answer_cell
            )
            combined = "\n\n".join(stmts.values()).strip()
            if ans_cell is not None and combined:
                _write_cell_multiline(ans_cell, combined)
                statements_written += len(stmts)
    output_docx.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_docx))
    return {
        "controls_in_vault": len(controls),
        "tables_in_template": len(anchors),
        "controls_matched": matched,
        "statements_written": statements_written,
        "origination_providers_written": providers_written,
        "output_docx": str(output_docx),
    }
