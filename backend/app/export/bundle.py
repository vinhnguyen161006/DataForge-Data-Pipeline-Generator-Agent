"""Assemble the standalone hand-over package of one approved version (FR-18)."""

import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.agents.schemas import DataDesign
from app.metabase import client, layout
from app.metabase.builder import serving_queries
from app.metabase.cards import Catalog, metabase_payload
from app.metabase.pages import dashboard_pages
from app.publisher import postgres
from app.publisher.postgres import serving_schema_name

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "templates" / "export"
TEMPLATE_ONLY = "requirements.in"
SHARED_SCRIPTS = {
    "scripts/publish_to_postgres.py": postgres,
    "scripts/metabase_client.py": client,
    "scripts/dashboard_layout.py": layout,
}
ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
FILE_MODE = 0o644 << 16
SCRIPT_MODE = 0o755 << 16


class ExportManifest(BaseModel):
    project_slug: str
    code_version_id: str
    version: int
    approval_fingerprint: str
    code_hash: str
    tests_hash: str
    files: dict[str, str] = {}


def _json(value: Any) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def _source(path: Path) -> bytes:
    return path.read_text(encoding="utf-8").encode()


def dashboard_config(name: str, slug: str, design: DataDesign, catalog: Catalog) -> dict[str, Any]:
    schema = serving_schema_name(slug)
    return {
        "name": name,
        "slug": slug,
        "schema": schema,
        "tables": sorted(design.mart_tables()),
        "pages": dashboard_pages(design),
        "cards": [
            {
                "key": query.key,
                "kind": query.kind,
                "page": query.page,
                "second_dimension": query.second_dimension,
                "filters": query.filters,
                "spec": metabase_payload(query, 0),
            }
            for query in serving_queries(design, catalog, schema)
        ],
    }


def build_export_files(
    project_files: dict[str, bytes],
    *,
    manifest: ExportManifest,
    dashboard: dict[str, Any],
    source_manifest: dict[str, Any],
    verification_report: dict[str, Any],
) -> dict[str, bytes]:
    """Lay out the package; the ZIP and the pull request both use exactly these files."""
    files = {
        path.relative_to(TEMPLATE_DIR).as_posix(): _source(path)
        for path in sorted(TEMPLATE_DIR.rglob("*"))
        if path.is_file() and path.name != TEMPLATE_ONLY and "__pycache__" not in path.parts
    }
    files |= {f"project/{path}": content for path, content in project_files.items()}
    files |= {path: _source(Path(str(module.__file__))) for path, module in SHARED_SCRIPTS.items()}
    files |= {
        "dashboard.json": _json(dashboard),
        "source_manifest.json": _json(source_manifest),
        "verification_report.json": _json(verification_report),
    }
    hashes = {path: hashlib.sha256(content).hexdigest() for path, content in files.items()}
    files["manifest.json"] = _json(
        manifest.model_copy(update={"files": hashes}).model_dump(mode="json")
    )
    return dict(sorted(files.items()))


def build_zip(files: dict[str, bytes]) -> bytes:
    """Pack the files so that one approved version always gives the same bytes."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in sorted(files.items()):
            entry = zipfile.ZipInfo(path, ZIP_TIMESTAMP)
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.create_system = 3
            entry.external_attr = SCRIPT_MODE if path.endswith(".sh") else FILE_MODE
            archive.writestr(entry, content)
    return buffer.getvalue()
