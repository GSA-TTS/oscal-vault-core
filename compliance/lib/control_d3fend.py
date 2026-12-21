"""Deterministic, review-only SP 800-53 Rev. 5 / D3FEND workbook projection."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import posixpath
import re
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from jsonschema import Draft202012Validator, ValidationError

CORE_ROOT = Path(__file__).resolve().parents[2]
SCHEMA = CORE_ROOT / "compliance/schemas/canonical/control_d3fend_schema_v1.json"
SHEET = "SP 800-53 Revision 5--d3fend"
HEADERS = [
    "Control Identifier",
    "Control (or Control Enhancement) Name",
    "Type",
    "Relation",
    "D3FEND Techniques",
    "Notes",
    "Proposed new tech",
    "Discussion",
    "Related Controls",
]
FIELDS = [
    "identifier",
    "name",
    "type",
    "relation",
    "techniques",
    "notes",
    "proposed_technique",
    "discussion",
    "related_controls",
]
CONTROL = re.compile(r"([A-Z]{2})-(\d+)(?:\((\d+)\))?")
URL = re.compile(r"\b(?:https?://|www\.)[^\s<>]+", re.IGNORECASE)
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")


def encode(document: dict) -> str:
    return json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def workbook_rows(path: Path) -> list[tuple[int, list[str]]]:
    """Read the named sheet, never pivot dashboards, cached formulas, or author metadata."""
    with ZipFile(path) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        namespace, separator, local_name = workbook.tag.rpartition("}")
        if not separator or local_name != "workbook" or not namespace.startswith("{"):
            raise ValueError("Expected a namespaced workbook root")
        ns = {"s": namespace[1:]}
        sheets = [
            s
            for s in workbook.findall("s:sheets/s:sheet", ns)
            if s.get("name") == SHEET
        ]
        if len(sheets) != 1:
            raise ValueError(f"Expected exactly one sheet named {SHEET}")
        relationship_ids = [
            value for key, value in sheets[0].attrib.items() if key.endswith("}id")
        ]
        if len(relationship_ids) != 1:
            raise ValueError("Expected exactly one worksheet relationship identifier")
        rel_id = relationship_ids[0]
        relations = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = [
            r.get("Target")
            for r in relations
            if r.get("Id") == rel_id and r.get("TargetMode") != "External"
        ]
        if len(targets) != 1:
            raise ValueError("Missing internal worksheet relationship")
        target = targets[0]
        member = (
            target.lstrip("/")
            if target.startswith("/")
            else posixpath.normpath("xl/" + target)
        )
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            strings = [
                "".join(t.text or "" for t in item.findall(".//s:t", ns))
                for item in ET.fromstring(archive.read("xl/sharedStrings.xml")).findall(
                    "s:si", ns
                )
            ]
        result = []
        for row in ET.fromstring(archive.read(member)).findall("s:sheetData/s:row", ns):
            values = [""] * len(HEADERS)
            for cell in row.findall("s:c", ns):
                if cell.find("s:f", ns) is not None:
                    raise ValueError(
                        f"Formula not allowed in catalog cell {cell.get('r')}"
                    )
                value = cell.findtext("s:v", default="", namespaces=ns)
                if cell.get("t") == "s":
                    value = strings[int(value)]
                elif cell.get("t") == "inlineStr":
                    value = "".join(t.text or "" for t in cell.findall(".//s:t", ns))
                column = re.sub(r"\d", "", cell.get("r", ""))
                if column not in "ABCDEFGHI" or len(column) != 1:
                    if value.strip():
                        raise ValueError(f"Unexpected populated column {column}")
                    continue
                values[ord(column) - ord("A")] = value
            if any(v.strip() for v in values):
                result.append((int(row.get("r")), values))
        if not result or result[0] != (1, HEADERS):
            raise ValueError(
                "Workbook headers differ from the supported nine-column contract"
            )
        return result[1:]


def extract_source(path: Path, source: Path, provenance: Path) -> None:
    rows = workbook_rows(path)
    redactions = []
    sanitized = []
    for number, values in rows:
        for index, original in enumerate(values):
            value = original
            for pattern, placeholder, kind in [
                (URL, "<REDACTED_URL>", "url"),
                (EMAIL, "<POC_EMAIL>", "email"),
            ]:
                value, count = pattern.subn(placeholder, value)
                if count:
                    redactions.append(
                        {
                            "row": number,
                            "column": HEADERS[index],
                            "count": count,
                            "kind": kind,
                        }
                    )
            values[index] = value
        sanitized.append([number, *values])
    source.parent.mkdir(parents=True, exist_ok=True)
    with source.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["source_row", *HEADERS])
        writer.writerows(sanitized)
    provenance.write_text(
        encode(
            {
                "filename": path.name,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "worksheet": SHEET,
                "redactions": redactions,
                "excluded_worksheets": ["dashboard views", "types"],
            }
        ),
        encoding="utf-8",
    )


def normalize(raw: dict, row: int) -> dict:
    match = CONTROL.fullmatch(raw["identifier"].strip())
    if not match or not raw["name"].strip():
        raise ValueError(f"Invalid control identifier/name at row {row}")
    family, number, enhancement = match.groups()
    kind = raw["type"].strip().lower() or None
    relation = raw["relation"].strip().lower() or None
    if kind not in {None, "policy", "technical"} or relation not in {
        None,
        "broader",
        "narrower",
        "exactly",
        "same",
    }:
        raise ValueError(f"Unknown type/relation at row {row}")
    techniques = raw["techniques"].strip()
    status = (
        "unspecified"
        if not techniques
        else "not-applicable"
        if techniques == "NA"
        else "mapped"
    )
    techniques = (
        [] if status != "mapped" else [v.strip() for v in techniques.split("|")]
    )
    if any(not re.fullmatch(r"D3-[A-Z0-9]+", t) for t in techniques):
        raise ValueError(f"Invalid technique at row {row}")
    related = raw["related_controls"].strip()
    related_status = (
        "unspecified"
        if not related
        else "none"
        if related.lower() == "none."
        else "listed"
    )
    related_ids = []
    if related_status == "listed":
        related_ids = [
            re.sub(r"\s", "", item).rstrip(".") for item in related.split(",")
        ]
        if any(not CONTROL.fullmatch(item) for item in related_ids):
            raise ValueError(f"Invalid related control at row {row}")
    return {
        "id": f"{family.lower()}-{int(number)}"
        + (f".{int(enhancement)}" if enhancement else ""),
        "family": family.lower(),
        "enhancement": int(enhancement) if enhancement else None,
        "name": raw["name"].strip(),
        "type": kind,
        "relation": relation,
        "mapping_status": status,
        "techniques": techniques,
        "related_controls_status": related_status,
        "related_controls": related_ids,
        "source_row": row,
        "raw": raw,
    }


def validate(document: dict, schema: Path = SCHEMA) -> None:
    contract = json.loads(schema.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(contract)
    Draft202012Validator(contract).validate(document)
    ids, rows = set(), set()
    for control in document["controls"]:
        if control != normalize(control["raw"], control["source_row"]):
            raise ValueError(
                f"Normalized fields disagree with source row {control['source_row']}"
            )
        if control["id"] in ids or control["source_row"] in rows:
            raise ValueError("Duplicate control identifier or source row")
        ids.add(control["id"])
        rows.add(control["source_row"])
    if URL.search(encode(document)) or EMAIL.search(encode(document)):
        raise ValueError("Unredacted URL/email in canonical catalog")


def build(source: Path, provenance: Path, *, schema: Path = SCHEMA) -> dict:
    controls = []
    with source.open(encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        if next(reader) != ["source_row", *HEADERS]:
            raise ValueError("Unexpected CSV headers")
        for values in reader:
            if len(values) != len(HEADERS) + 1:
                raise ValueError("Unexpected CSV column count")
            controls.append(
                normalize(dict(zip(FIELDS, values[1:], strict=True)), int(values[0]))
            )
    controls.sort(
        key=lambda c: (
            c["family"],
            int(c["id"].split("-")[1].split(".")[0]),
            c["enhancement"] or 0,
        )
    )
    document = {
        "schema_version": "1.0.0",
        "catalog": "NIST SP 800-53 Rev. 5 / D3FEND annotations",
        "purpose": "reference-only; not implementation evidence or control approval",
        "source": {
            **json.loads(provenance.read_text(encoding="utf-8")),
            "csv_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        },
        "controls": controls,
    }
    validate(document, schema=schema)
    return document


def run_cli(
    argv: list[str] | None = None,
    *,
    default_source: Path | None = None,
    default_provenance: Path | None = None,
    default_output: Path | None = None,
    default_schema: Path = SCHEMA,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--xlsx",
        type=Path,
        help="Extract a sanitized CSV source and provenance from a local workbook",
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=default_source,
        required=default_source is None,
    )
    parser.add_argument(
        "--provenance",
        type=Path,
        default=default_provenance,
        required=default_provenance is None,
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=default_output,
        required=default_output is None,
    )
    parser.add_argument("--schema", type=Path, default=default_schema)
    parser.add_argument(
        "--check", action="store_true", help="Validate and reject drift without writing"
    )
    parser.add_argument(
        "--validate", type=Path, help="Validate an existing canonical JSON file"
    )
    args = parser.parse_args(argv)
    try:
        if args.validate:
            validate(
                json.loads(args.validate.read_text(encoding="utf-8")),
                schema=args.schema,
            )
            print("Canonical catalog is valid")
            return 0
        if args.xlsx:
            if args.check:
                raise ValueError("--xlsx and --check cannot be combined")
            extract_source(args.xlsx, args.source, args.provenance)
        document = build(args.source, args.provenance, schema=args.schema)
        rendered = encode(document)
        if args.check:
            if (
                not args.out.exists()
                or args.out.read_text(encoding="utf-8") != rendered
            ):
                raise ValueError("Canonical catalog drift; run make control-d3fend")
        else:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(rendered, encoding="utf-8")
        print(
            f"{'Checked' if args.check else 'Wrote'} {len(document['controls'])} controls: {args.out}"
        )
        return 0
    except (ValueError, OSError, ET.ParseError, ValidationError) as error:
        parser.exit(1, f"ERROR: {error}\n")
