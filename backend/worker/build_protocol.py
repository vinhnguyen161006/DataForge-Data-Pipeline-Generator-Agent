"""Metadata-only protocol between the build parent and its confined children."""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.ingest.manifest import BatchManifest
from app.jobs.reports import RewriteTask
from worker.duckdb_runtime import DuckDBLimits
from worker.profile_protocol import ProfileIdentity

REQUEST_NAME = "request.json"
RESPONSE_NAME = "response.json"
DATABASE_NAME = "warehouse.duckdb"
MAX_RESPONSE_BYTES = 16 * 1024 * 1024


class SandboxJob(BaseModel):
    """Identity and inputs resolved by the parent from live queue ownership."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    identity: ProfileIdentity
    code_version_id: uuid.UUID
    code_dir: str
    code_hash: str
    tests_hash: str
    manifest: BatchManifest
    variables: dict[str, str]
    build_database: str | None = None
    tasks: list[RewriteTask] = Field(default_factory=list)
    repeats: int = 1
    max_seconds: int = 1


class BuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["build", "measure"]
    variables: dict[str, str]
    limits: DuckDBLimits


class BenchmarkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["benchmark"] = "benchmark"
    variables: dict[str, str]
    limits: DuckDBLimits
    tasks: list[RewriteTask]
    repeats: int
    max_seconds: int
