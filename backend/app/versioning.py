import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel


class VersionParts(BaseModel):
    design_hash: str
    code_hash: str
    tests_hash: str
    batch_id: str
    execution_job_id: str
    report_hash: str

    def fingerprint(self) -> str:
        """Identify the exact design, code, tests, batch, run and report under review."""
        return canonical_json_hash(self)


class StaleApprovalError(Exception):
    def __init__(self, changed: list[str]):
        self.changed = changed
        super().__init__(f"Approval is stale; changed parts: {', '.join(changed)}")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json_hash(value: Any) -> str:
    """Hash JSON deterministically, rejecting non-JSON numeric values."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    content = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return sha256_bytes(content.encode("utf-8"))


def hash_file_map(files: Mapping[str, bytes]) -> str:
    """Hash {relative posix path: content} independently of insertion order."""
    return canonical_json_hash({path: sha256_bytes(content) for path, content in files.items()})


def read_tree(root: Path) -> dict[str, bytes]:
    """Read every regular file under root, refusing symlinks that could escape it."""
    files: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("A version tree cannot contain symlinks")
        if path.is_file():
            files[path.relative_to(root).as_posix()] = path.read_bytes()
    return files


def assert_approval_matches(approved: VersionParts, current: VersionParts) -> None:
    """Raise StaleApprovalError naming every part that changed since approval (FR-13)."""
    before = approved.model_dump()
    changed = [name for name, value in current.model_dump().items() if before[name] != value]
    if changed:
        raise StaleApprovalError(changed)
