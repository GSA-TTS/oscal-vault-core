"""Tests for the declarative DOCX template customizer and fill-back engine."""

from __future__ import annotations

import json

import docx

from compliance.lib.control_guidance import ControlGuidance
from compliance.lib.docx_customizer import (
    _cell_xml_text,
    _clean_multiline_cell,
    apply_post_build_customizations,
    apply_pre_build_customizations,
    detect_customizer,
    load_customizer_profile,
)
from compliance.lib.docx_customizer_fillback import (
    fill_docx_from_vault,
    load_vault_controls,
)
from compliance.lib.vault import build_vault


def _add_ccc_cis_table(
    doc: docx.Document,
    control_id: str,
    *,
    status_line: str = "☒ Implemented",
    origination_line: str = "☒ Hybrid Control with cloud.gov",
    pre_describe_text: str = "cloud.gov:\nPlatform enforces UAA account policies.",
    parts: dict[str, str] | None = None,
    single_answer: str | None = None,
):
    nrows = 4 + (1 if pre_describe_text else 0) + (len(parts) if parts else 1)
    table = doc.add_table(rows=nrows, cols=2)
    table.rows[0].cells[0].text = control_id
    table.rows[0].cells[1].text = "Control Summary Information"

    s_cell = table.rows[1].cells[0].merge(table.rows[1].cells[1])
    s_cell.text = "Implementation Status:"
    s_cell.add_paragraph(status_line)
    s_cell.add_paragraph("☐ Planned")

    o_cell = table.rows[2].cells[0].merge(table.rows[2].cells[1])
    o_cell.text = "Control Origination:"
    o_cell.add_paragraph("☐ Inherited from: [Enter System’s Name]")
    o_cell.add_paragraph(origination_line)
    o_cell.add_paragraph("☐ System Specific Control")

    idx = 3
    if pre_describe_text:
        p_cell = table.rows[idx].cells[0].merge(table.rows[idx].cells[1])
        p_cell.text = pre_describe_text
        idx += 1

    d_cell = table.rows[idx].cells[0].merge(table.rows[idx].cells[1])
    d_cell.text = f"{control_id} Describe how the control is implemented."
    idx += 1

    if parts:
        for pk, val in parts.items():
            table.rows[idx].cells[0].text = f"Part {pk}"
            table.rows[idx].cells[1].text = val
            idx += 1
    else:
        a_cell = table.rows[idx].cells[0].merge(table.rows[idx].cells[1])
        a_cell.text = single_answer or ""
    return table


def test_detect_customizer_returns_none_for_standard_template():
    doc = docx.Document()
    _add_ccc_cis_table(doc, "AC-01", pre_describe_text="", single_answer="Implemented.")
    assert detect_customizer(doc) is None


def test_detect_customizer_matches_ccc_cloudgov_profile():
    doc = docx.Document()
    for i in range(1, 12):
        _add_ccc_cis_table(
            doc,
            f"AC-{i:02d}",
            pre_describe_text="cloud.gov:\nPlatform responsibility.",
            single_answer="Tenant narrative.",
        )
    profile = detect_customizer(doc)
    assert profile is not None
    assert profile["id"] == "gsa-sspp-2024-ccc-cloudgov"


def test_customizer_separates_pre_describe_row_and_preserves_multiline_prose(tmp_path):
    doc = docx.Document()
    id_tbl = doc.add_table(rows=2, cols=2)
    id_tbl.rows[0].cells[0].text = "Information System Name:"
    id_tbl.rows[0].cells[1].text = "Data.gov"
    id_tbl.rows[1].cells[0].text = "Information System Abbreviation:"
    id_tbl.rows[1].cells[1].text = "Data.gov"

    imp_tbl = doc.add_table(rows=4, cols=2)
    imp_tbl.rows[0].cells[0].text = "Security Objective"
    imp_tbl.rows[0].cells[1].text = "Impact Level"
    for r_i, (obj, lvl) in enumerate(
        [
            ("Confidentiality", "Moderate"),
            ("Integrity", "Moderate"),
            ("Availability", "Low"),
        ],
        start=1,
    ):
        imp_tbl.rows[r_i].cells[0].text = obj
        imp_tbl.rows[r_i].cells[1].text = lvl

    doc.add_paragraph("AC-01: Policy and Procedures")
    doc.add_paragraph(
        "Develop and disseminate to [IT security personnel]:\n"
        "[Organization-level] access control policy;\n"
        "Designate an [CISO] to manage policy;\n"
        "Policy [annually] and following [policy changes];\n"
        "Procedures [every 3 years] and following [procedure changes]."
    )
    _add_ccc_cis_table(
        doc,
        "AC-01",
        origination_line="☒ Common Control Provided by GSA OCISO",
        pre_describe_text="GSA OCISO:\nPolicy is a common control.",
        parts={
            "a": "Paragraph one.\n\nParagraph two.",
            "b": "CISO manages policy.",
        },
    )
    src_docx = tmp_path / "draft.docx"
    doc.save(src_docx)

    oscal_ssp = {
        "system-security-plan": {
            "metadata": {"title": "SSP", "parties": [], "roles": []},
            "system-characteristics": {"system-name": "System Name"},
            "control-implementation": {
                "implemented-requirements": [
                    {
                        "control-id": "AC-1",
                        "implementation-status": {"state": "implemented"},
                        "control-origination": ["service-provider-corporate"],
                        "statements": [
                            {
                                "statement-id": "ac-1_stmt.a",
                                "description": "GSA OCISO: Policy is a common control. Paragraph one. Paragraph two.",
                            }
                        ],
                    }
                ]
            },
        }
    }
    guidance: dict[str, ControlGuidance] = {}
    profile = load_customizer_profile("gsa-sspp-2024-ccc-cloudgov")
    params, fips = apply_pre_build_customizations(
        src_docx, oscal_ssp, {}, None, guidance, None, profile=profile
    )
    notes = build_vault(
        oscal_ssp,
        plan_id="test-plan",
        control_parameters=params,
        control_guidance=guidance,
        fips199_data=fips,
    )
    notes = apply_post_build_customizations(notes, oscal_ssp)

    sys_note = next(n for n in notes if n.frontmatter.get("note_type") == "system")
    assert sys_note.frontmatter["name"] == "Data.gov"
    assert sys_note.frontmatter["acronym"] == "Data.gov"
    assert sys_note.frontmatter["security_objective_availability"] == "low"

    ctrl_note = next(n for n in notes if n.frontmatter.get("control_id") == "AC-01")
    assert ctrl_note.frontmatter["inherited_provider"] == "GSA OCISO"
    # core's wikilink field is never overwritten with a plain string
    inherited = ctrl_note.frontmatter.get("inherited_from")
    assert inherited is None or str(inherited).startswith("[[")
    assert "Designate an CISO to manage" in ctrl_note.body
    assert "GSA OCISO:\n> Policy is a common control." in ctrl_note.body
    assert "Paragraph one.\n\nParagraph two." in ctrl_note.body


def test_fill_docx_from_vault_roundtrips_multiline_and_origination(tmp_path):
    vault_dir = tmp_path / "vault"
    controls_dir = vault_dir / ".snapshots" / "current" / "Controls"
    controls_dir.mkdir(parents=True)
    (controls_dir / "AC-02.json").write_text(
        json.dumps(
            {
                "control_id": "AC-02",
                "implementation_status": "implemented",
                "origination": ["hybrid"],
                "hybrid_systems": ["cloud.gov"],
                "parameters": [],
                "body_sections": [
                    {
                        "heading": "Part a",
                        "content": "statement_part:: a\ninheritance_mode:: local\nimplementation_status:: implemented\n\ncloud.gov:\nSee Part b\n\nData.gov: Local account checks.",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    doc = docx.Document()
    _add_ccc_cis_table(
        doc,
        "AC-02",
        status_line="☐ Implemented",
        origination_line="☐ Hybrid Control with [list system(s) providing common portion(s)]",
        pre_describe_text="cloud.gov:\nPlatform UAA responsibility.",
        parts={"a": ""},
    )
    tpl_path = tmp_path / "template.docx"
    out_path = tmp_path / "filled.docx"
    doc.save(tpl_path)

    loaded = load_vault_controls(vault_dir)
    assert loaded["AC-02"]["provider_label"] == "cloud.gov"
    summary = fill_docx_from_vault(vault_dir, tpl_path, out_path)
    assert summary["controls_matched"] == 1
    assert summary["statements_written"] == 1
    assert summary["origination_providers_written"] == 1

    reloaded = docx.Document(out_path).tables[0]
    assert "☒ Implemented" in _cell_xml_text(reloaded.rows[1].cells[0])
    assert "☒ Hybrid Control with cloud.gov" in _cell_xml_text(
        reloaded.rows[2].cells[0]
    )
    assert (
        _clean_multiline_cell(reloaded.rows[5].cells[1])
        == "cloud.gov:\nSee Part b\n\nData.gov: Local account checks."
    )


def test_ccc_inherited_line_keeps_core_origination_flags():
    from compliance.lib.docx_customizer import _parse_origination_cell

    rules = load_customizer_profile("gsa-sspp-2024-ccc-cloudgov")["cis_table_rules"][
        "origination_patterns"
    ]
    text = (
        "Control Origination:\n"
        "\u2612 Inherited from the Common Control Catalog (CCC)\n"
        "\u2610 Hybrid Control with GSA OCISO\n"
        "\u2610 System Specific Control"
    )
    flags, _, _ = _parse_origination_cell(text, rules)
    assert flags == ["inherited", "service-provider-corporate"]
    flags, _, _ = _parse_origination_cell(
        text, {**rules, "ccc_inherited_is_corporate": False}
    )
    assert flags == ["inherited"]


def test_catalog_param_alignment_uses_real_catalog_ids_only_when_counts_match(
    monkeypatch,
):
    from compliance.lib import docx_customizer as dc

    monkeypatch.setattr(
        dc,
        "_control_statements",
        lambda: {
            "ac-1": [
                "{{ insert: param, ac-1_prm_1 }} and {{ insert: param, ac-01_odp.03 }}"
            ],
            "ac-2": [
                "{{ insert: param, ac-02_odp.01 }} {{ insert: param, ac-02_odp.02 }}"
            ],
        },
    )
    doc = docx.Document()
    doc.add_paragraph("AC-1: Policy [alpha value] and [beta value]")
    doc.add_paragraph("AC-2: Account [gamma value]")
    out = dc._extract_custom_parameters(
        doc, load_customizer_profile("gsa-sspp-2024-ccc-cloudgov")
    )
    assert [p.param_id for p in out["AC-01"]] == ["ac-1_prm_1", "ac-01_odp.03"]
    # count mismatch (1 value, 2 placeholders): fall back to synthetic numbering
    assert [p.param_id for p in out["AC-02"]] == ["ac-02_odp.01"]


def test_contact_parties_are_people_not_organizations():
    from compliance.lib.docx_customizer import _inject_contact_parties

    doc = docx.Document()
    tbl = doc.add_table(rows=5, cols=2)
    for i, (k, v) in enumerate(
        [
            ("Name", "Pat Example"),
            ("Title", "System Owner"),
            ("Address", "n/a"),
            ("Phone Number", "(555) 010-0000"),
            ("Email Address", "pat@example.com"),
        ]
    ):
        tbl.rows[i].cells[0].text = k
        tbl.rows[i].cells[1].text = v
    meta: dict = {}
    profile = load_customizer_profile("gsa-sspp-2024-ccc-cloudgov")
    _inject_contact_parties(meta, [tbl], profile)
    assert meta["parties"][0]["type"] == "person"

    ssp = {
        "system-security-plan": {
            "metadata": {"title": "t", **meta},
            "system-characteristics": {"system-name": "S"},
            "control-implementation": {"implemented-requirements": []},
        }
    }
    notes = build_vault(ssp, plan_id="p")
    assert not [n for n in notes if n.frontmatter.get("name") == "Pat Example"], (
        "a person party must not become an Organization note"
    )
