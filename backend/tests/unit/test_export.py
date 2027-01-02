import hashlib
import io
import json
import zipfile
from typing import Any

import httpx
import pytest

from app.export.bundle import ExportManifest, build_export_files, build_zip
from app.export.github_pr import PullRequestError, PullRequestTarget, open_pull_request
from app.services.exports import shareable_evidence

TARGET = PullRequestTarget(owner="acme", repo="warehouse", head_branch="dataforge/sales-v1")
FILES = {"README.md": b"hello\n", "infra/init.sh": b"#!/bin/bash\n"}


def export_files() -> dict[str, bytes]:
    return build_export_files(
        {"dbt_project.yml": b"name: p\n"},
        manifest=ExportManifest(
            project_slug="sales",
            code_version_id="1",
            version=1,
            approval_fingerprint="f",
            code_hash="c",
            tests_hash="t",
        ),
        dashboard={"cards": []},
        source_manifest={"files": []},
        verification_report={},
    )


def test_zip_is_deterministic_and_every_file_is_in_the_manifest() -> None:
    files = export_files()
    content = build_zip(files)
    assert build_zip(dict(reversed(export_files().items()))) == content
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        packed = {name: archive.read(name) for name in archive.namelist()}
    assert packed == files
    manifest = json.loads(packed.pop("manifest.json"))
    assert manifest["files"] == {
        path: hashlib.sha256(body).hexdigest() for path, body in packed.items()
    }


def test_exported_scripts_do_not_import_the_platform() -> None:
    for path, content in export_files().items():
        if path.endswith(".py"):
            lines = [line.strip() for line in content.decode().splitlines()]
            assert not [line for line in lines if line.startswith(("from app", "import app"))], path


class FakeGitHub:
    """Keeps branches, trees and pull requests like the Git Data API does."""

    def __init__(self) -> None:
        self.branches = {"main": "commit-base"}
        self.commits = {"commit-base": "tree-base"}
        self.trees: dict[str, dict[str, str]] = {"tree-base": {"src/user.py": "x"}}
        self.pulls: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/repos/acme/warehouse/")
        self.calls.append((request.method, path))
        body = json.loads(request.content) if request.content else {}
        match request.method, path.split("/"):
            case "GET", ["git", "ref", "heads", *name]:
                commit = self.branches.get("/".join(name))
                if commit is None:
                    return httpx.Response(404)
                return httpx.Response(200, json={"object": {"sha": commit}})
            case "GET", ["git", "commits", commit]:
                return httpx.Response(200, json={"tree": {"sha": self.commits[commit]}})
            case "POST", ["git", "trees"]:
                tree = {**self.trees[body["base_tree"]]}
                tree.update({entry["path"]: entry["content"] for entry in body["tree"]})
                sha = next((key for key, value in self.trees.items() if value == tree), None)
                sha = sha or f"tree-{len(self.trees)}"
                self.trees[sha] = tree
                return httpx.Response(201, json={"sha": sha})
            case "POST", ["git", "commits"]:
                self.commits["commit-new"] = body["tree"]
                return httpx.Response(201, json={"sha": "commit-new"})
            case "POST", ["git", "refs"]:
                self.branches[body["ref"].removeprefix("refs/heads/")] = body["sha"]
                return httpx.Response(201, json={})
            case "GET", ["pulls"]:
                return httpx.Response(200, json=self.pulls)
            case "POST", ["pulls"]:
                self.pulls.append({**body, "html_url": f"https://pr/{len(self.pulls) + 1}"})
                return httpx.Response(201, json=self.pulls[-1])
        return httpx.Response(500)


async def test_pull_request_is_created_once_and_never_merged() -> None:
    github = FakeGitHub()
    transport = httpx.MockTransport(github)
    for _ in range(2):
        url = await open_pull_request("t", TARGET, FILES, "Title", "Body", transport=transport)
        assert url == "https://pr/1"
    assert len(github.pulls) == 1
    assert github.trees[github.commits["commit-new"]] == {
        "src/user.py": "x",
        **{path: content.decode() for path, content in FILES.items()},
    }
    assert github.branches["main"] == "commit-base"
    assert not [path for _, path in github.calls if "merge" in path]


async def test_pull_request_leaves_a_branch_with_other_content_alone() -> None:
    github = FakeGitHub()
    github.branches[TARGET.head_branch] = "commit-base"
    with pytest.raises(PullRequestError, match="other content"):
        await open_pull_request(
            "t", TARGET, FILES, "Title", "Body", transport=httpx.MockTransport(github)
        )
    assert github.branches[TARGET.head_branch] == "commit-base"
    assert github.pulls == []


def test_exported_evidence_has_counts_but_no_data_rows() -> None:
    """The package may land in a public repository, so it never carries rows of the batch."""
    evidence: dict[str, Any] = {
        "run_error": "ConversionException: Conversion Error: Could not convert string "
        "'Jane O'Neil' to INT32 when casting from source column name",
        "equivalence": {
            "equivalent": False,
            "only_in_left": 2,
            "sample_only_in_left": [["Jane O'Neil", "1"]],
            "sample_only_in_right": [["Jane O'Neil", "2"]],
        },
        "code_version_id": "c1",
    }
    exported = shareable_evidence(evidence)
    assert "Neil" not in json.dumps(exported)
    assert exported["equivalence"] == {"equivalent": False, "only_in_left": 2}
    assert "to INT32 from source column name" in exported["run_error"]
    assert exported["code_version_id"] == "c1"


def test_exported_evidence_without_a_comparison_is_unchanged() -> None:
    evidence = {"run_error": None, "equivalence": None, "timed_out": True}
    assert shareable_evidence(evidence) == evidence
