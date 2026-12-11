"""Synthetic-only tests for read-only Word comment/revision intake."""

from __future__ import annotations

import json
import warnings
from pathlib import Path
from zipfile import ZipFile

import pytest

from compliance.lib.docx_review_intake import (
    IntakeError,
    _match_candidates,
    _xml,
    intake,
    summary,
)

NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def package(path: Path, body: str, comments: str | None = None, extra=None) -> None:
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "word/document.xml",
            f"<w:document {NS}><w:body>{body}</w:body></w:document>",
        )
        if comments is not None:
            archive.writestr(
                "word/comments.xml", f"<w:comments {NS}>{comments}</w:comments>"
            )
        for name, xml in (extra or {}).items():
            archive.writestr(name, xml)


def comment(cid: str = "0") -> str:
    return (
        f'<w:comment w:id="{cid}" w:author="Synthetic Reviewer">'
        "<w:p><w:r><w:t>Review wording</w:t></w:r></w:p></w:comment>"
    )


def anchor(cid: str = "0") -> str:
    return (
        f'<w:commentRangeStart w:id="{cid}"/>'
        "<w:r><w:t>quoted</w:t></w:r>"
        f'<w:commentRangeEnd w:id="{cid}"/>'
        f'<w:r><w:commentReference w:id="{cid}"/></w:r>'
    )


def control_table(content: str, heading: str = "CA-05Control Summary") -> str:
    return (
        "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>"
        f"{heading}"
        "</w:t></w:r></w:p></w:tc></w:tr>"
        f"<w:tr><w:tc><w:p>{content}</w:p></w:tc></w:tr></w:tbl>"
    )


@pytest.fixture
def review_vault(tmp_path: Path) -> tuple[Path, Path]:
    vault = tmp_path / "vault"
    (vault / "Controls").mkdir(parents=True)
    return tmp_path / "review.docx", vault


def test_comments_are_extracted_but_never_applied(review_vault) -> None:
    review, vault = review_vault
    package(
        review,
        "".join(f"<w:p>{anchor(str(index))}</w:p>" for index in range(9)),
        "".join(comment(str(index)) for index in range(9)),
    )
    report = intake(review, vault)
    assert len(report["comments"]) == 9
    assert report["anchor_errors"] == []
    assert report["apply_allowed"] is False
    assert "submitted_baseline_missing" in report["blockers"]
    assert all(item["disposition"] == "pending" for item in report["comments"])


def test_candidate_does_not_choose_provider(review_vault) -> None:
    review, vault = review_vault
    note = vault / "Controls/CA-05.md"
    original = (
        "---\nimplementation_status: implemented\nprovider_responses: []\n---\noriginal"
    )
    note.write_text(original, encoding="utf-8")
    package(review, control_table(anchor()), comment())
    target = intake(review, vault)["comments"][0]["candidate_targets"][0]
    assert target["control_id"] == "CA-5"
    assert target["provider_uuid"] is None
    assert note.read_text(encoding="utf-8") == original


def test_response_conflict_is_not_approved(review_vault) -> None:
    review, vault = review_vault
    (vault / "Controls/CA-05.md").write_text(
        "---\nimplementation_status: not-applicable\nprovider_responses:\n"
        "- part: Whole control\n  provider: Synthetic\n  status: implemented\n"
        "---\n# Statement Parts\n\n## Whole control\n\n### Synthetic\n\nquoted\n",
        encoding="utf-8",
    )
    package(review, control_table(anchor()), comment())
    response = intake(review, vault)["comments"][0]["candidate_targets"][0][
        "response_candidates"
    ][0]
    assert response["status_conflict"] is True
    assert response["match"] == "unselected"
    assert response["approval"] is None


def test_invalid_candidate_note_fails(review_vault) -> None:
    review, vault = review_vault
    (vault / "Controls/CA-05.md").write_text("invalid", encoding="utf-8")
    package(review, control_table(anchor()), comment())
    with pytest.raises(IntakeError):
        intake(review, vault)


def test_long_quote_suggests_but_never_selects_field() -> None:
    text = "A sufficiently long synthetic implementation quote for matching"
    response = {"current_value": text, "match": "unselected", "approval": None}
    _match_candidates([{"response_candidates": [response]}], [{"text": text}])
    assert response["match"] == "quoted_substring_candidate"
    assert response["approval"] is None


def test_cross_paragraph_anchor(review_vault) -> None:
    review, vault = review_vault
    body = (
        '<w:p><w:commentRangeStart w:id="0"/><w:r><w:t>first</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>second</w:t></w:r><w:commentRangeEnd w:id="0"/></w:p>'
    )
    package(review, body, comment())
    assert intake(review, vault)["comments"][0]["anchors"][0]["text"] == "firstsecond"


def test_revision_types_preserved(review_vault) -> None:
    review, vault = review_vault
    package(
        review,
        '<w:p><w:ins w:id="1"><w:r><w:t>new</w:t></w:r></w:ins>'
        '<w:del w:id="2"><w:r><w:delText>old</w:delText></w:r></w:del>'
        '<w:rPrChange w:id="3"/></w:p>',
    )
    records = intake(review, vault)["revisions"]
    assert [record["kind"] for record in records] == ["ins", "del", "rPrChange"]
    assert records[1]["text"] == "old"


def test_table_grid_change_preserved(review_vault) -> None:
    review, vault = review_vault
    package(
        review,
        '<w:tbl><w:tblGrid><w:tblGridChange w:id="1"/></w:tblGrid></w:tbl>',
    )
    assert intake(review, vault)["revisions"][0]["kind"] == "tblGridChange"


def test_difference_is_unattributed(review_vault, tmp_path: Path) -> None:
    review, vault = review_vault
    baseline = tmp_path / "baseline.docx"
    package(baseline, "<w:p><w:r><w:t>before</w:t></w:r></w:p>")
    package(review, "<w:p><w:r><w:t>after</w:t></w:r></w:p>")
    report = intake(review, vault, baseline)
    assert report["differences"][0]["disposition"] == "unattributed"
    assert report["baseline_verified"] is False


def test_unclosed_range_blocks(review_vault) -> None:
    review, vault = review_vault
    package(review, '<w:p><w:commentRangeStart w:id="0"/></w:p>', comment())
    assert "anchor_errors" in intake(review, vault)["blockers"]


def test_orphan_comment_blocks(review_vault) -> None:
    review, vault = review_vault
    package(review, "<w:p/>", comment())
    assert "comment_without_range" in intake(review, vault)["anchor_errors"]


def test_duplicate_comment_fails(review_vault) -> None:
    review, vault = review_vault
    package(review, "<w:p/>", comment() + comment())
    with pytest.raises(IntakeError):
        intake(review, vault)


def test_modern_comment_extension_blocks(review_vault) -> None:
    review, vault = review_vault
    package(
        review,
        "<w:p/>",
        extra={"word/commentsExtended.xml": "<comments/>"},
    )
    assert "unsupported_review_parts" in intake(review, vault)["blockers"]


def test_metadata_masks_prose_and_identity(review_vault) -> None:
    review, vault = review_vault
    package(review, f"<w:p>{anchor()}</w:p>", comment())
    safe = json.dumps(summary(intake(review, vault)))
    assert "Synthetic Reviewer" not in safe
    assert "Review wording" not in safe
    assert "quoted" not in safe


def test_stable_feedback_ids(review_vault) -> None:
    review, vault = review_vault
    package(review, f"<w:p>{anchor()}</w:p>", comment())
    assert intake(review, vault) == intake(review, vault)


def test_malformed_xml_fails(review_vault) -> None:
    review, vault = review_vault
    package(review, "<broken>")
    with pytest.raises(IntakeError):
        intake(review, vault)


def test_declarations_rejected() -> None:
    for data in (b"<!DOCTYPE x><x/>", "<!DOCTYPE x><x/>".encode("utf-16")):
        with pytest.raises(IntakeError):
            _xml(data)


def test_not_docx_fails(review_vault) -> None:
    review, vault = review_vault
    review.write_text("not a zip", encoding="utf-8")
    with pytest.raises(IntakeError):
        intake(review, vault)


def test_duplicate_package_part_fails(review_vault) -> None:
    review, vault = review_vault
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with ZipFile(review, "w") as archive:
            archive.writestr("word/document.xml", "<w:document/>")
            archive.writestr("word/document.xml", "<w:document/>")
    with pytest.raises(IntakeError, match="DUPLICATE"):
        intake(review, vault)


def test_package_entry_limit_fails(review_vault) -> None:
    review, vault = review_vault
    with ZipFile(review, "w") as archive:
        archive.writestr("word/document.xml", "<w:document/>")
        for index in range(4096):
            archive.writestr(f"word/extra-{index}.xml", "<extra/>")
    with pytest.raises(IntakeError, match="LIMIT"):
        intake(review, vault)


def test_custom_schema_and_candidate_resolver(review_vault) -> None:
    review, vault = review_vault
    package(review, control_table(anchor()), comment())

    def resolver(control_id, _vault):
        return [{"control_id": control_id, "custom": True}]

    report = intake(
        review,
        vault,
        schema="consumer.review.v1",
        candidate_resolver=resolver,
    )
    assert report["schema"] == "consumer.review.v1"
    assert report["comments"][0]["candidate_targets"] == [
        {"control_id": "CA-5", "custom": True}
    ]


def test_enhancement_candidate_uses_canonical_note_name(review_vault) -> None:
    review, vault = review_vault
    (vault / "Controls/AC-02(01).md").write_text(
        "---\nimplementation_status: implemented\nprovider_responses: []\n---\n",
        encoding="utf-8",
    )
    package(review, control_table(anchor(), "AC-2(1)Control Summary"), comment())
    target = intake(review, vault)["comments"][0]["candidate_targets"][0]
    assert target["note"] == "Controls/AC-02(01).md"
