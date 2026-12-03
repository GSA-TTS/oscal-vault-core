"""Declarative pattern-matching customizer for SSPP DOCX template variants.

Keeps the core parser (``fismatic``), anchor detector (``control_table_anchors``),
filler (``control_table_fill``), and vault builder (``vault``) untouched while
adapting template-specific structural patterns at the ingestion and fill-back
boundaries.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from docx import Document
from docx.document import Document as DocxDocument
from docx.table import Table

from compliance.lib.control_checkbox_vocab import (
    CHECKBOX_GLYPHS,
    ORIGINATION_KEY_PATTERNS,
    UNCHECKED_GLYPH,
)
from compliance.lib.control_guidance import ControlGuidance
from compliance.lib.control_parameters import (
    _CONTROL_HEADING,
    _is_placeholder,
    _iter_body_items,
)
from compliance.lib.control_table_anchors import find_control_tables
from compliance.lib.vault import (
    _ODP_PLACEHOLDER_RE,
    _control_statements,
    _oscal_control_key,
    canonical_control_id,
)

_CUSTOMIZERS_DIR = Path(__file__).resolve().parents[1] / "datacontracts" / "customizers"
_NS = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")
_DESCRIBE_ROW_RE = re.compile(
    r"\bdescribe\s+how\s+the\s+(?:control|customer\s+responsibility)\b|\bwhat\s+is\s+the\s+solution\b",
    re.IGNORECASE,
)


@dataclass
class CustomControlParameter:
    """ODP parameter record with an optional catalog-aligned param_id."""

    control_id: str
    value: str
    ordinal: int = 0
    param_id_override: str | None = None

    @property
    def param_id(self) -> str:
        if self.param_id_override:
            return self.param_id_override
        base = self.control_id.lower().replace("(", ".").replace(")", "")
        return f"{base}_odp.{self.ordinal:02d}"


def _cell_xml_text(cell: Any) -> str:
    """Return cell text including runs inside <w:sdt> content controls and <w:br/> breaks."""
    tc = getattr(cell, "_tc", None)
    if tc is None:
        return getattr(cell, "text", "") or ""
    lines = [
        "".join(
            "\n"
            if str(t.tag).endswith("}br")
            else (t.text or "" if str(t.tag).endswith("}t") else "")
            for t in p.iter()
        )
        for p in tc.iterchildren()
        if str(p.tag).endswith("}p")
    ]
    return "\n".join(lines) if lines else (getattr(cell, "text", "") or "")


def _clean_multiline_cell(cell: Any) -> str:
    """Preserve paragraph breaks inside a table cell while normalizing spaces."""
    raw = _cell_xml_text(cell)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def load_customizer_profile(name_or_path: str | Path) -> dict[str, Any]:
    """Load a declarative customizer YAML profile by id or file path."""
    p = Path(name_or_path)
    if not p.is_file():
        p = _CUSTOMIZERS_DIR / f"{name_or_path}.yaml"
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def detect_customizer(docx_source: str | Path | DocxDocument) -> dict[str, Any] | None:
    """Return the first customizer profile matching ``docx_source``, or None."""
    if not _CUSTOMIZERS_DIR.is_dir():
        return None
    doc = (
        docx_source
        if isinstance(docx_source, DocxDocument)
        else Document(str(docx_source))
    )
    anchors = find_control_tables(doc)
    for path in sorted(_CUSTOMIZERS_DIR.glob("*.yaml")):
        profile = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if _matches_profile(anchors, profile.get("match") or {}):
            return profile
    return None


def _matches_profile(anchors: list[Any], match_spec: dict[str, Any]) -> bool:
    prefixes = tuple(
        str(p).lower() for p in (match_spec.get("pre_describe_row_prefixes") or [])
    )
    min_tables = int(match_spec.get("min_pre_describe_tables", 10))
    matched = 0
    for a in anchors:
        rows = a.table.rows
        desc_idx = next(
            (
                i
                for i, r in enumerate(rows)
                if _DESCRIBE_ROW_RE.search(_cell_xml_text(r.cells[0]))
            ),
            None,
        )
        if desc_idx is not None and desc_idx > 3:
            pre = _cell_xml_text(rows[desc_idx - 1].cells[0]).strip().lower()
            if not prefixes or pre.startswith(prefixes):
                matched += 1
    return matched >= min_tables


def _clean_provider(raw: str | None, ignored: set[str]) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip().rstrip(".")
    if "[" not in cleaned and cleaned.endswith("]"):
        cleaned = cleaned[:-1].strip()
    if not cleaned or cleaned.lower() in ignored or cleaned.startswith("["):
        return None
    return cleaned


def _parse_origination_cell(
    text: str, rules: dict[str, Any]
) -> tuple[list[str], str | None, list[str]]:
    ignored = {str(s).lower() for s in (rules.get("ignored_placeholders") or [])}
    inh_re = rules.get("inherited_from_regex", r"inherited\s+from:?\s*(.+)")
    corp_re = rules.get(
        "common_control_provider_regex", r"common\s+control\s+provided\s+by:?\s*(.+)"
    )
    hyb_re = rules.get(
        "hybrid_with_regex",
        r"(?:shared\s+between|hybrid\s+control\s+with:?)\s+(.+?)(?:;|\)|$)",
    )
    flags: list[str] = []
    inherited_from: str | None = None
    hybrid_systems: list[str] = []
    for raw_line in text.splitlines():
        s = raw_line.strip()
        if not s or s[0] not in CHECKBOX_GLYPHS or s[0] == UNCHECKED_GLYPH:
            continue
        body = s.lstrip("".join(CHECKBOX_GLYPHS)).strip()
        no_parens = re.sub(r"\([^)]*\)", "", body.lower()).strip()
        for key, pat in ORIGINATION_KEY_PATTERNS:
            if (
                key == "service_provider_corporate"
                and "common control catalog" in no_parens
                and rules.get("ccc_inherited_is_corporate", True) is False
            ):
                continue
            if re.search(pat, no_parens, re.IGNORECASE):
                oscal_val = key.replace("_", "-")
                if oscal_val not in flags:
                    flags.append(oscal_val)
        if "inherited" in flags and not inherited_from:
            m = re.search(inh_re, body, re.IGNORECASE)
            inherited_from = _clean_provider(m.group(1) if m else None, ignored)
        if "service-provider-corporate" in flags and not inherited_from:
            m = re.search(corp_re, body, re.IGNORECASE)
            inherited_from = _clean_provider(m.group(1) if m else None, ignored)
        if "hybrid" in flags and not hybrid_systems:
            m = re.search(hyb_re, body, re.IGNORECASE)
            cleaned = _clean_provider(m.group(1) if m else None, ignored)
            if cleaned:
                hybrid_systems = [
                    p.strip().strip(",")
                    for p in re.split(r"\s+and\s+|,\s*", cleaned)
                    if p.strip()
                ]
    return flags, inherited_from, hybrid_systems


def _customize_cis_tables(
    doc: DocxDocument,
    oscal_ssp: dict[str, Any],
    control_guidance: dict[str, ControlGuidance],
    profile: dict[str, Any],
) -> None:
    rules = profile.get("cis_table_rules") or {}
    orig_rules = rules.get("origination_patterns") or {}
    ssp_root = oscal_ssp.get("system-security-plan", oscal_ssp)
    reqs = (ssp_root.get("control-implementation") or {}).get(
        "implemented-requirements", []
    )
    req_by_cid = {
        canonical_control_id(r.get("control-id") or ""): r
        for r in reqs
        if r.get("control-id")
    }
    part_re = re.compile(r"^(?:part|req\.?)\s+([a-z0-9]+)\s*$", re.IGNORECASE)
    for anchor in find_control_tables(doc):
        cid = canonical_control_id(anchor.control_id)
        req = req_by_cid.get(cid)
        if req is None:
            continue
        rows = anchor.table.rows
        orig_idx = next(
            (
                i
                for i, r in enumerate(rows)
                if anchor.origination_cell
                and r.cells[0]._tc is anchor.origination_cell._tc
            ),
            2,
        )
        desc_idx = next(
            (
                i
                for i in range(orig_idx + 1, len(rows))
                if _DESCRIBE_ROW_RE.search(_cell_xml_text(rows[i].cells[0]))
            ),
            None,
        )
        if desc_idx is not None:
            g = control_guidance.setdefault(cid, ControlGuidance(control_id=cid))
            g.describe_prompt = _clean_multiline_cell(rows[desc_idx].cells[0])
            for pre_i in range(orig_idx + 1, desc_idx):
                pre_txt = _clean_multiline_cell(rows[pre_i].cells[0])
                if pre_txt and pre_txt not in g.instruction_blocks:
                    g.instruction_blocks.append(pre_txt)
            by_part: dict[str, str] = {}
            for r_i in range(desc_idx + 1, len(rows)):
                lbl = _cell_xml_text(rows[r_i].cells[0]).strip()
                val = _clean_multiline_cell(rows[r_i].cells[-1])
                if not val or _DESCRIBE_ROW_RE.search(lbl):
                    continue
                pm = part_re.match(lbl)
                pkey = pm.group(1).lower() if pm else "a"
                by_part[pkey] = f"{by_part[pkey]}\n\n{val}" if pkey in by_part else val
            if by_part:
                req["statements"] = [
                    {
                        "statement-id": f"{req['control-id'].strip().lower()}_stmt.{pk}",
                        "uuid": str(uuid.uuid5(_NS, f"stmt:{cid}:{pk}")),
                        "description": text,
                    }
                    for pk, text in by_part.items()
                ]
        if anchor.status_cell is not None:
            from fismatic.parser import (
                _status_to_oscal_state,
                parse_implementation_status,
            )

            st_flags = parse_implementation_status(_cell_xml_text(anchor.status_cell))
            req["implementation-status"] = {"state": _status_to_oscal_state(st_flags)}
        if anchor.origination_cell is not None:
            flags, inh_from, hyb_sys = _parse_origination_cell(
                _cell_xml_text(anchor.origination_cell), orig_rules
            )
            if flags:
                req["control-origination"] = flags
            if inh_from:
                req["_customizer_inherited_from"] = inh_from
            if hyb_sys:
                req["_customizer_hybrid_systems"] = hyb_sys


def _extract_custom_parameters(
    doc: DocxDocument, profile: dict[str, Any]
) -> dict[str, list[CustomControlParameter]]:
    rules = profile.get("parameter_rules") or {}
    max_len = int(rules.get("max_bracket_length", 3000))
    align_ids = bool(rules.get("align_catalog_placeholder_ids", True))
    bracket_re = re.compile(rf"\[([^\[\]]{{2,{max_len}}})\]")
    blocks: dict[str, list[str]] = {}
    current: str | None = None
    for kind, payload in _iter_body_items(doc):
        if kind == "cis":
            current = None
            continue
        s = (payload or "").strip()
        if not s:
            continue
        m = _CONTROL_HEADING.match(s)
        if m:
            current = canonical_control_id(m.group(1))
            blocks.setdefault(current, []).append(s)
        elif current:
            blocks.setdefault(current, []).append(s)
    stmts_map = _control_statements()
    out: dict[str, list[CustomControlParameter]] = {}
    for cid, paras in blocks.items():
        vals = [
            " ".join(m.group(1).split())
            for m in bracket_re.finditer("\n".join(paras))
            if not _is_placeholder(m.group(1).strip())
        ]
        if not vals:
            continue
        cat_pids: list[str] = []
        for ln in stmts_map.get(_oscal_control_key(cid), []):
            for pm in _ODP_PLACEHOLDER_RE.finditer(ln):
                pid = pm.group(1).strip()
                if pid not in cat_pids:
                    cat_pids.append(pid)
        # Catalog ids mix ``_odp.NN`` and ``_prm_N`` styles (e.g. ac-1_prm_1 next to
        # ac-01_odp.03). Aligning to them is what lets the filled values substitute
        # into the catalog statement text, so mixed styles within a control are
        # expected; only align when every placeholder has a value.
        use_cat = align_ids and len(vals) == len(cat_pids)
        out[cid] = [
            CustomControlParameter(
                control_id=cid,
                value=v,
                ordinal=idx + 1,
                param_id_override=cat_pids[idx] if use_cat else None,
            )
            for idx, v in enumerate(vals)
        ]
    return out


def _customize_front_matter(
    doc: DocxDocument, oscal_ssp: dict[str, Any], profile: dict[str, Any]
) -> list[dict[str, Any]] | None:
    ssp_root = oscal_ssp.setdefault("system-security-plan", oscal_ssp)
    sc = ssp_root.setdefault("system-characteristics", {})
    metadata = ssp_root.setdefault("metadata", {})
    fips199_types: list[dict[str, Any]] = []
    contact_tables: list[Table] = []
    for table in doc.tables[:35]:
        if not table.rows:
            continue
        c0 = _cell_xml_text(table.rows[0].cells[0]).strip()
        hdrs = [_cell_xml_text(c).strip() for c in table.rows[0].cells]
        if c0 == "Information System Name:" and len(hdrs) >= 2:
            if sc.get("system-name") in (None, "", "System Name", "Untitled System"):
                sc["system-name"] = hdrs[1]
            if len(table.rows) > 1:
                abbr = _cell_xml_text(table.rows[1].cells[-1]).strip()
                if abbr:
                    sc["system-name-short"] = abbr
        elif hdrs == ["Security Objective", "Impact Level"]:
            sil = sc.setdefault("security-impact-level", {})
            rank = {"low": 1, "moderate": 2, "high": 3}
            max_lvl = "low"
            for r in table.rows[1:]:
                obj = _cell_xml_text(r.cells[0]).strip().lower()
                lvl = _cell_xml_text(r.cells[-1]).strip().lower()
                if (
                    obj in ("confidentiality", "integrity", "availability")
                    and lvl in rank
                ):
                    sil[f"security-objective-{obj}"] = lvl
                    if rank[lvl] > rank[max_lvl]:
                        max_lvl = lvl
            sc["security-sensitivity-level"] = max_lvl
        elif hdrs == [
            "Information Type",
            "Confidentiality",
            "Integrity",
            "Availability",
        ]:
            for r in table.rows[1:]:
                vals = [_cell_xml_text(c).strip() for c in r.cells]
                if len(vals) >= 4 and vals[0]:
                    fips199_types.append(
                        {
                            "title": vals[0],
                            "description": vals[0],
                            "confidentiality-impact": {"base": vals[1].lower()},
                            "integrity-impact": {"base": vals[2].lower()},
                            "availability-impact": {"base": vals[3].lower()},
                        }
                    )
        elif c0 == "System Operational Status":
            for r in table.rows[1:]:
                txt = _cell_xml_text(r.cells[0]).strip()
                if txt and txt[0] in CHECKBOX_GLYPHS and txt[0] != UNCHECKED_GLYPH:
                    lbl = txt.lstrip("".join(CHECKBOX_GLYPHS)).strip().lower()
                    sc["status"] = {
                        "state": "under-development"
                        if "development" in lbl
                        else ("operational" if "operational" in lbl else "other")
                    }
        elif c0 == "Organization Name" and len(hdrs) >= 2:
            _inject_org_party(metadata, hdrs[1])
        elif c0 == "Name" and len(table.rows) >= 5:
            contact_tables.append(table)
    _inject_contact_parties(metadata, contact_tables, profile)
    return fips199_types or None


def _inject_org_party(metadata: dict[str, Any], org_name: str) -> None:
    if not org_name:
        return
    parties = [
        p
        for p in (metadata.get("parties") or [])
        if p.get("name") != "Cloud Service Provider"
    ]
    roles = metadata.setdefault("roles", [])
    rid = "organization"
    if not any(r.get("id") == rid for r in roles):
        roles.append({"id": rid, "title": "Organization"})
    puuid = str(uuid.uuid5(_NS, f"party:{org_name}"))
    parties.insert(
        0,
        {"uuid": puuid, "type": "organization", "name": org_name, "role-ids": [rid]},
    )
    metadata["parties"] = parties


def _inject_contact_parties(
    metadata: dict[str, Any], tables: list[Table], profile: dict[str, Any]
) -> None:
    front_rules = profile.get("front_matter_rules") or {}
    role_specs = front_rules.get("contact_occurrence_roles") or []
    party_type = front_rules.get("contact_party_type", "person")
    parties = metadata.setdefault("parties", [])
    roles = metadata.setdefault("roles", [])
    resp_parties = metadata.setdefault("responsible-parties", [])
    for idx, tbl in enumerate(tables):
        if idx >= len(role_specs):
            break
        spec = role_specs[idx]
        kv = {
            _cell_xml_text(r.cells[0]).strip().lower(): _cell_xml_text(
                r.cells[-1]
            ).strip()
            for r in tbl.rows
        }
        name = kv.get("name") or ""
        if not name:
            continue
        rid, rtitle = spec["role_id"], spec["title"]
        if not any(r.get("id") == rid for r in roles):
            roles.append({"id": rid, "title": rtitle})
        puuid = str(uuid.uuid5(_NS, f"party:{name}:{rid}"))
        party: dict[str, Any] = {
            "uuid": puuid,
            "type": party_type,
            "name": name,
            "role-ids": [rid],
        }
        if kv.get("email address"):
            party["email-addresses"] = [kv["email address"]]
        if kv.get("phone number"):
            party["telephone-numbers"] = [{"number": kv["phone number"]}]
        if not any(p.get("uuid") == puuid for p in parties):
            parties.append(party)
        rp = next((x for x in resp_parties if x.get("role-id") == rid), None)
        if rp is None:
            resp_parties.append({"role-id": rid, "party-uuids": [puuid]})
        elif puuid not in rp.setdefault("party-uuids", []):
            rp["party-uuids"].append(puuid)


def _customize_narrative_and_diagrams(
    doc: DocxDocument, narrative: dict[str, Any] | None, profile: dict[str, Any]
) -> None:
    if not narrative:
        return
    srules = profile.get("section_and_diagram_rules") or {}
    stop_headings = set(srules.get("truncate_system_environment_before_headings") or [])
    fig_re = re.compile(srules.get("figure_caption_regex", r"^Figure\s+\d"), re.I)
    objs = {o.get("object_name"): o for o in (narrative.get("objects") or [])}
    ssp_obj = objs.get("oscal_ssp")
    if ssp_obj and stop_headings:
        env = (ssp_obj.get("properties") or {}).get("system_environment_description")
        if isinstance(env, str) and "Table 10-1." in env:
            ssp_obj["properties"]["system_environment_description"] = env.split(
                "The following table identifies the virtual and physical components"
            )[0].strip()
    diag_obj = objs.get("oscal_x_diagram")
    if diag_obj is not None:
        captions = [
            p.text.strip()
            for p in doc.paragraphs
            if p.text and fig_re.match(p.text.strip())
        ]
        if captions:
            diag_obj.setdefault("properties", {})["caption"] = "\n\n".join(captions)
            if "caption" in (diag_obj.get("unfilled") or []):
                diag_obj["unfilled"].remove("caption")


def apply_pre_build_customizations(
    docx_path: str | Path,
    oscal_ssp: dict[str, Any],
    control_params: dict[str, list[Any]],
    narrative: dict[str, Any] | None,
    control_guidance: dict[str, ControlGuidance],
    fips199_data: list[dict[str, Any]] | None,
    *,
    profile: dict[str, Any],
) -> tuple[dict[str, list[Any]], list[dict[str, Any]] | None]:
    """Apply pattern-matched customizations before ``build_vault`` runs."""
    doc = Document(str(docx_path))
    extracted_fips = _customize_front_matter(doc, oscal_ssp, profile)
    _customize_cis_tables(doc, oscal_ssp, control_guidance, profile)
    custom_params = _extract_custom_parameters(doc, profile)
    _customize_narrative_and_diagrams(doc, narrative, profile)
    return custom_params or control_params, fips199_data or extracted_fips


def apply_post_build_customizations(
    notes: list[Any], oscal_ssp: dict[str, Any]
) -> list[Any]:
    """Enrich built ``VaultNote`` objects with customizer-recovered metadata."""
    ssp_root = oscal_ssp.get("system-security-plan", oscal_ssp)
    sc = ssp_root.get("system-characteristics") or {}
    abbr = sc.get("system-name-short")
    reqs = (ssp_root.get("control-implementation") or {}).get(
        "implemented-requirements", []
    )
    req_by_cid = {
        canonical_control_id(r.get("control-id") or ""): r
        for r in reqs
        if r.get("control-id")
    }
    for note in notes:
        fm = getattr(note, "frontmatter", None) or {}
        if fm.get("note_type") == "system" and abbr and not fm.get("acronym"):
            fm["acronym"] = abbr
        elif fm.get("note_type") == "control":
            cid = fm.get("control_id")
            req = req_by_cid.get(cid) if cid else None
            if req:
                inh = req.get("_customizer_inherited_from")
                hyb = req.get("_customizer_hybrid_systems")
                # ``inherited_from`` / ``hybrid_systems`` stay core's wikilinks; the
                # provider names recovered from the document go in their own fields.
                if inh:
                    fm["inherited_provider"] = inh
                if hyb:
                    fm["hybrid_providers"] = list(hyb)
            # Ensure multi-line describe prompts inside Template guidance stay quoted
            if note.body and "> [!note]- Template guidance" in note.body:
                note.body = _fix_guidance_blockquote(note.body)
    return notes


def _fix_guidance_blockquote(body: str) -> str:
    lines = body.splitlines()
    out: list[str] = []
    in_callout = False
    for line in lines:
        if line.startswith("> [!note]- Template guidance"):
            in_callout = True
            out.append(line)
        elif in_callout:
            if line == "" or line.startswith("# "):
                in_callout = False
                out.append(line)
            elif not line.startswith(">"):
                out.append(f"> {line}")
            else:
                out.append(line)
        else:
            out.append(line)
    return "\n".join(out) + "\n"
