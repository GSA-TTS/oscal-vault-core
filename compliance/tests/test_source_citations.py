"""Tests for fail-closed git-blob citation and uncertainty gating."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from compliance.lib.source_citations import (
    git_source_tree,
    is_safe_source_path,
    validate_source_findings,
    validate_topology_proposal,
    verify_blob_citation,
)


def _init_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Test User"], check=True
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True
    )
    (repo / "README.md").write_text(
        "# Demo Service\nline 2\nline 3\nline 4\n", encoding="utf-8"
    )
    (repo / "src").mkdir()
    (repo / "src/app.py").write_text(
        "def handler():\n    return 200\n", encoding="utf-8"
    )
    (repo / ".env.production").write_text(
        "TOKEN=should-not-be-read\n", encoding="utf-8"
    )
    (repo / "docs").mkdir()
    (repo / "docs/generated.md").write_text("generated\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "-m", "initial"], check=True
    )
    rev = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    return repo, rev


def test_is_safe_source_path_rejects_secrets_and_traversal():
    assert is_safe_source_path("README.md")
    assert is_safe_source_path("src/app.py")
    assert not is_safe_source_path("")
    assert not is_safe_source_path("/etc/passwd")
    assert not is_safe_source_path("../README.md")
    assert not is_safe_source_path(".env")
    assert not is_safe_source_path(".env.local")
    assert not is_safe_source_path("config/secrets/api.json")
    assert not is_safe_source_path("certs/server.pem")
    assert not is_safe_source_path("infra/terraform.tfstate")


def test_git_source_tree_uses_committed_blobs_not_dirty_worktree(tmp_path):
    repo, rev = _init_repo(tmp_path)
    # Modify worktree after commit and add an untracked file
    (repo / "README.md").write_text("only one line now\n", encoding="utf-8")
    (repo / "untracked.py").write_text("x = 1\n", encoding="utf-8")

    tree = git_source_tree(repo, rev, excluded_roots=("docs",))
    assert "README.md" in tree
    assert "src/app.py" in tree
    assert ".env.production" not in tree
    assert "docs/generated.md" not in tree
    assert "untracked.py" not in tree

    # Line 4 still exists in committed blob even though worktree has 1 line
    prov = verify_blob_citation(
        repo, rev, {"path": "README.md", "lines": [1, 4]}, tree=tree, item_id="readme"
    )
    assert prov["item"] == "readme"
    assert prov["lines"] == [1, 4]
    assert prov["revision"] == rev

    with pytest.raises(ValueError, match="line range outside source blob"):
        verify_blob_citation(
            repo, rev, {"path": "README.md", "lines": [1, 5]}, tree=tree
        )
    with pytest.raises(ValueError, match="safe tracked source blob"):
        verify_blob_citation(
            repo, rev, {"path": ".env.production", "lines": [1, 1]}, tree=tree
        )


def test_validate_source_findings_enforces_citations_and_suggestions(tmp_path):
    repo, rev = _init_repo(tmp_path)
    payload = {
        "schema_version": 1,
        "repository_revision": rev,
        "method": "llm-assisted",
        "author": "opencode-reviewer",
        "findings": [
            {
                "id": "system-purpose",
                "section": "system",
                "status": "source-supported",
                "text": "Demo Service handles HTTP requests.",
                "suggested_field": "system_name",
                "evidence": [{"path": "README.md", "lines": [1, 2]}],
            },
            {
                "id": "ac-2-narrative",
                "section": "control",
                "status": "source-supported",
                "control_id": "ac-2.1",
                "part_id": "a",
                "text": "Handler authenticates requests.",
                "evidence": [{"path": "src/app.py", "lines": [1, 2]}],
            },
            {
                "id": "egress-hypothesis",
                "section": "boundary",
                "status": "hypothesis",
                "text": "Outbound traffic may traverse a shared proxy.",
                "evidence": [],
            },
        ],
    }
    res = validate_source_findings(
        repo,
        rev,
        payload,
        valid_control_ids=("AC-02(01)",),
        valid_statement_parts={"AC-02(01)": ("a", "b")},
    )
    assert res["source_supported_ids"] == ["system-purpose", "ac-2-narrative"]
    assert res["pending_review_ids"] == ["egress-hypothesis"]
    assert len(res["provenance"]) == 2

    # Disallow suggested_field that attempts to set approval or owner
    bad = dict(
        payload, findings=[dict(payload["findings"][0], suggested_field="owner")]
    )
    with pytest.raises(ValueError, match="suggested_field cannot set"):
        validate_source_findings(repo, rev, bad)


def test_validate_topology_proposal_tracks_unknowns_and_hypotheses(tmp_path):
    repo, rev = _init_repo(tmp_path)
    proposal = {
        "schema_version": 1,
        "repository_revision": rev,
        "system_name": "Demo Service",
        "environment": "unknown",
        "date": "2026-12-01",
        "nodes": [
            {
                "id": "web-app",
                "title": "Web App",
                "boundary": "inside",
                "kind": "component",
                "status": "source-supported",
                "evidence": [{"path": "src/app.py", "lines": [1, 2]}],
            },
            {
                "id": "ext-client",
                "title": "External Client",
                "boundary": "outside",
                "kind": "actor",
                "status": "hypothesis",
                "evidence": [],
            },
        ],
        "flows": [
            {
                "id": "https-req",
                "from": "ext-client",
                "to": "web-app",
                "data": "HTTPS request",
                "protocol": "HTTPS",
                "authentication": "TLS",
                "storage": "None",
                "status": "source-supported",
                "evidence": [{"path": "README.md", "lines": [1, 2]}],
            }
        ],
        "unknown_fields": ["flows/https-req/authentication"],
        "assumptions": ["Assuming public client traffic enters via HTTPS."],
    }

    res = validate_topology_proposal(repo, rev, proposal)
    assert not res["ready_for_generation"]
    assert set(res["pending_clarifications"]) == {
        "environment",
        "flows/https-req/authentication",
        "nodes/ext-client/review",
        "assumptions/0",
    }

    answered = validate_topology_proposal(
        repo,
        rev,
        proposal,
        answers={
            "environment": "Production",
            "flows/https-req/authentication": "mTLS",
            "nodes/ext-client/review": "confirmed",
            "assumptions/0": "confirmed",
        },
    )
    assert answered["ready_for_generation"]
    assert answered["pending_clarifications"] == []
