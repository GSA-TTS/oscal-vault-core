from __future__ import annotations

import copy
from pathlib import Path
from zipfile import ZipFile

import pytest
from jsonschema import ValidationError

from compliance.lib.control_d3fend import (
    FIELDS,
    HEADERS,
    SHEET,
    build,
    encode,
    extract_source,
    normalize,
    run_cli,
    validate,
    workbook_rows,
)


def fixture_workbook(path: Path, *, formula: bool = False, extra: bool = False) -> None:
    from xml.sax.saxutils import escape

    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    cells = "".join(
        f'<c r="{chr(65 + i)}1" t="inlineStr"><is><t>{escape(h)}</t></is></c>'
        for i, h in enumerate(HEADERS)
    )
    values = [
        "AC-2(1)",
        "Automated System Account Management",
        "",
        "Broader",
        "D3-MFA|D3-AL",
        "",
        "",
        "Visit https://example.invalid/guide or contact sec@example.invalid",
        "None.",
    ]
    row = "".join(
        f'<c r="{chr(65 + i)}2" t="inlineStr"><is><t>{escape(v)}</t></is></c>'
        for i, v in enumerate(values)
    )
    if formula:
        row += '<c r="J2"><f>1+1</f><v>2</v></c>'
    if extra:
        row += '<c r="J2" t="inlineStr"><is><t>unexpected</t></is></c>'
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{ns}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="{SHEET}" r:id="rId7"/></sheets></workbook>',
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships><Relationship Id="rId7" Target="worksheets/custom.xml"/></Relationships>',
        )
        archive.writestr(
            "xl/worksheets/custom.xml",
            f'<worksheet xmlns="{ns}"><sheetData><row r="1">{cells}</row><row r="2">{row}</row></sheetData></worksheet>',
        )


def test_import_resolves_sheet_relationship_and_redacts(tmp_path: Path) -> None:
    workbook = tmp_path / "mapping.xlsx"
    fixture_workbook(workbook)
    source, provenance = tmp_path / "source.csv", tmp_path / "source.json"
    original = workbook.read_bytes()
    extract_source(workbook, source, provenance)
    assert workbook.read_bytes() == original
    document = build(source, provenance)
    control = document["controls"][0]
    assert control["id"] == "ac-2.1"
    assert control["techniques"] == ["D3-MFA", "D3-AL"]
    assert control["relation"] == "broader"
    assert control["type"] is None
    assert control["raw"]["discussion"] == "Visit <REDACTED_URL> or contact <POC_EMAIL>"
    assert document["source"]["redactions"] == [
        {"row": 2, "column": "Discussion", "count": 1, "kind": "url"},
        {"row": 2, "column": "Discussion", "count": 1, "kind": "email"},
    ]


@pytest.mark.parametrize(
    "field,value",
    [
        ("relation", "equivalent"),
        ("type", "implemented"),
        ("techniques", "D3-AL|bogus"),
        ("related_controls", "see note"),
    ],
)
def test_unknown_annotations_fail_closed(field: str, value: str) -> None:
    raw = dict.fromkeys(FIELDS, "")
    raw.update(identifier="AC-2(1)", name="Example")
    raw[field] = value
    with pytest.raises(ValueError):
        normalize(raw, 2)


@pytest.mark.parametrize(
    "mutation", ["duplicate", "normalized", "extra", "url", "empty_mapping"]
)
def test_validation_rejects_invalid_documents(tmp_path: Path, mutation: str) -> None:
    workbook = tmp_path / "mapping.xlsx"
    fixture_workbook(workbook)
    source, provenance = tmp_path / "source.csv", tmp_path / "source.json"
    extract_source(workbook, source, provenance)
    document = build(source, provenance)
    control = document["controls"][0]
    if mutation == "duplicate":
        document["controls"].append(copy.deepcopy(control))
    elif mutation == "normalized":
        control["id"] = "ac-999"
    elif mutation == "extra":
        control["implemented"] = True
    elif mutation == "url":
        control["raw"]["notes"] = "https://example.invalid/private"
    else:
        control["mapping_status"] = "mapped"
        control["techniques"] = []
    with pytest.raises((ValueError, ValidationError)):
        validate(document)


@pytest.mark.parametrize("option", ["formula", "extra"])
def test_workbook_rejects_lossy_inputs(tmp_path: Path, option: str) -> None:
    workbook = tmp_path / "mapping.xlsx"
    fixture_workbook(workbook, **{option: True})
    with pytest.raises(ValueError):
        workbook_rows(workbook)


def test_run_cli_roundtrip_and_drift_check(tmp_path: Path) -> None:
    workbook = tmp_path / "mapping.xlsx"
    fixture_workbook(workbook)
    source, provenance, output = (
        tmp_path / "source.csv",
        tmp_path / "source.json",
        tmp_path / "out.json",
    )
    assert (
        run_cli(
            [
                "--xlsx",
                str(workbook),
                "--source",
                str(source),
                "--provenance",
                str(provenance),
                "--out",
                str(output),
            ]
        )
        == 0
    )
    assert (
        run_cli(
            [
                "--check",
                "--source",
                str(source),
                "--provenance",
                str(provenance),
                "--out",
                str(output),
            ]
        )
        == 0
    )
    assert encode(build(source, provenance)) == output.read_text(encoding="utf-8")
