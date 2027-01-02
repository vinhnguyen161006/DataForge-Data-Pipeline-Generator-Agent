"""Rebuild the warehouse mart and the dashboard from CSV files, without the platform.

Usage: run_pipeline.py [build|publish|dashboard]... (all three steps by default)
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "project"
SCRIPTS = ROOT / "scripts"
RAW = Path(os.environ.get("PIPELINE_RAW_DIR", ROOT / "data" / "raw")).resolve()
WORK = Path(os.environ.get("PIPELINE_WORK_DIR", ROOT / "work")).resolve()
DATABASE = WORK / "warehouse.duckdb"
CHUNK_BYTES = 1024 * 1024


def run(*command: str, **environment: str) -> None:
    subprocess.run(command, check=True, env={**os.environ, **environment})


def batch_identity(files: list[str]) -> str:
    digest = hashlib.sha256()
    for name in files:
        digest.update(name.encode())
        with (RAW / name).open("rb") as source:
            while chunk := source.read(CHUNK_BYTES):
                digest.update(chunk)
    return digest.hexdigest()[:32]


def build() -> None:
    """Stage a complete batch and build it from scratch; a failed test stops everything."""
    shutil.rmtree(WORK / "staged", ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)
    DATABASE.unlink(missing_ok=True)
    configs = PROJECT / "read_configs.json"
    loader = PROJECT / "scripts" / "load_csv.py"
    run(sys.executable, str(loader), str(RAW), str(WORK / "staged"), str(configs))
    variables = {
        "raw_dir": str(WORK / "staged"),
        "batch_id": batch_identity(sorted(json.loads(configs.read_text(encoding="utf-8")))),
        "loaded_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
    }
    run(
        str(Path(sys.executable).with_name("dbt")),
        "build",
        "--project-dir",
        str(PROJECT),
        "--profiles-dir",
        str(PROJECT),
        "--target-path",
        str(WORK / "target"),
        "--log-path",
        str(WORK / "logs"),
        "--vars",
        json.dumps(variables),
        "--no-send-anonymous-usage-stats",
        DATAFORGE_DUCKDB_PATH=str(DATABASE),
    )


def publish() -> None:
    dashboard = json.loads((ROOT / "dashboard.json").read_text(encoding="utf-8"))
    script = SCRIPTS / "publish_to_postgres.py"
    run(sys.executable, str(script), str(DATABASE), dashboard["slug"], *dashboard["tables"])


def dashboard() -> None:
    run(sys.executable, str(SCRIPTS / "build_dashboard.py"))


STEPS = {"build": build, "publish": publish, "dashboard": dashboard}

if __name__ == "__main__":
    for step in sys.argv[1:] or list(STEPS):
        STEPS[step]()
