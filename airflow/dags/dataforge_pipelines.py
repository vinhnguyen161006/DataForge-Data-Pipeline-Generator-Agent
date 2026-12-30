"""One DAG per published pipeline, built from this fixed template (FR-16).

The only input per project is data: projects/<id>/approved/dag_config.json, which the
backend replaces after each publication. The backend also decides which batch is next
and queues the publication, so Airflow holds no warehouse or database credentials.
"""

import datetime
import json
import logging
import os
import re
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

from airflow.sdk import DAG, task
from airflow.sdk.exceptions import AirflowSkipException

DATA_ROOT = Path(os.environ.get("DATAFORGE_DATA_ROOT", "/data"))
CONFIG_GLOB = "projects/*/approved/dag_config.json"
DBT_BIN = Path(os.environ.get("DATAFORGE_DBT_BIN", "/opt/dbt-venv/bin/dbt"))
BACKEND_URL = os.environ.get("DATAFORGE_BACKEND_URL", "http://backend:8000")
UUID_PATTERN = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
NAME_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,200}")
REQUEST_TIMEOUT_SECONDS = 30
PUBLISH_POLL_SECONDS = 5
BUILD_TIMEOUT = datetime.timedelta(minutes=30)
PUBLISH_TIMEOUT = datetime.timedelta(minutes=60)
OUTPUT_TAIL = 4000

logger = logging.getLogger(__name__)


def load_pipeline_config(path: Path) -> dict[str, Any] | None:
    """Read one pointer file; a malformed one is logged and never hides other pipelines."""
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
        if not NAME_PATTERN.fullmatch(config["pipeline_id"]):
            raise ValueError("the pipeline id is not a valid DAG name")
        if not UUID_PATTERN.fullmatch(config["code_version_id"]):
            raise ValueError("the code version is not a UUID")
        if config["project_id"] != path.parents[1].name:
            raise ValueError("the project does not match its directory")
    except (OSError, ValueError, KeyError, TypeError):
        logger.exception("Skipping invalid pipeline config %s", path)
        return None
    return config


def call_backend(
    config: dict[str, Any], path: str, body: dict[str, str] | None = None
) -> dict[str, Any]:
    request = urllib.request.Request(
        f"{BACKEND_URL}/api/pipelines/{config['project_id']}/{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {os.environ.get('DATAFORGE_SERVICE_TOKEN', '')}",
        },
    )
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        return json.load(response)


@task(retries=2, retry_delay=datetime.timedelta(minutes=1))
def find_batch(config: dict[str, Any]) -> str:
    """Skip when no complete new batch exists; fail when its schema changed (FR-17)."""
    answer = call_backend(config, "next-batch")
    if answer["status"] == "none":
        raise AirflowSkipException("No new complete batch")
    if answer["status"] == "schema_changed":
        raise RuntimeError("The new batch has another schema; an Engineer must review it")
    return answer["batch_id"]


@task(execution_timeout=BUILD_TIMEOUT)
def dbt_build(config: dict[str, Any], batch_id: str) -> str:
    """Build the approved version from scratch in the workspace of this batch."""
    project_dir = DATA_ROOT / "projects" / config["project_id"]
    workspace = project_dir / "scheduled" / batch_id
    shutil.rmtree(workspace, ignore_errors=True)
    shutil.copytree(project_dir / "approved" / config["code_version_id"], workspace / "project")
    raw = project_dir / "batches" / batch_id / "raw"
    environment = {
        "PATH": f"{DBT_BIN.parent}:/usr/bin:/bin",
        "HOME": str(workspace),
        "DBT_PROFILES_DIR": str(workspace / "project"),
        "DATAFORGE_DUCKDB_PATH": str(workspace / "warehouse.duckdb"),
    }
    variables = {
        "raw_dir": str(workspace / "raw"),
        "batch_id": batch_id,
        "loaded_at": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d %H:%M:%S"),
    }
    commands = [
        [
            str(DBT_BIN.with_name("python")),
            "scripts/load_csv.py",
            str(raw),
            str(workspace / "raw"),
            "read_configs.json",
        ],
        [
            str(DBT_BIN),
            "build",
            "--target-path",
            str(workspace / "target"),
            "--log-path",
            str(workspace / "logs"),
            "--threads",
            str(config.get("dbt_threads", 2)),
            "--vars",
            json.dumps(variables),
            "--no-send-anonymous-usage-stats",
        ],
    ]
    for command in commands:
        result = subprocess.run(
            command, cwd=workspace / "project", env=environment, capture_output=True, text=True
        )
        if result.returncode != 0:
            raise RuntimeError((result.stdout + result.stderr)[-OUTPUT_TAIL:])
    return batch_id


@task(retries=3, retry_delay=datetime.timedelta(minutes=1), execution_timeout=PUBLISH_TIMEOUT)
def publish(config: dict[str, Any], batch_id: str) -> None:
    """Queue the publication and wait for the publisher; repeating it duplicates nothing."""
    job = call_backend(
        config,
        "publications",
        {"batch_id": batch_id, "code_version_id": config["code_version_id"]},
    )
    while job["status"] in {"queued", "running"}:
        time.sleep(PUBLISH_POLL_SECONDS)
        job = call_backend(config, f"publications/{job['job_id']}")
    if job["status"] != "succeeded":
        raise RuntimeError(f"Publication failed: {job['error']}")


def build_dag(config: dict[str, Any]) -> DAG:
    with DAG(
        dag_id=f"dataforge_{config['pipeline_id']}",
        schedule=config.get("schedule"),
        start_date=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
        catchup=False,
        max_active_runs=1,
        tags=["dataforge"],
    ) as dag:
        publish(config, dbt_build(config, find_batch(config)))
    return dag


for config_path in sorted(DATA_ROOT.glob(CONFIG_GLOB)):
    pipeline_config = load_pipeline_config(config_path)
    if pipeline_config is not None:
        globals()[f"dataforge_{pipeline_config['pipeline_id']}"] = build_dag(pipeline_config)
