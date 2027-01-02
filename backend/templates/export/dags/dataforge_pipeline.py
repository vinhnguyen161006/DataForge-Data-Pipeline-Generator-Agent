"""Run the exported pipeline on a schedule in your own Airflow.

PIPELINE_HOME is the unpacked bundle and PIPELINE_PYTHON a Python environment with
requirements.txt installed. A failed build or test stops the run before publication.
"""

import datetime
import json
import os
import subprocess
from pathlib import Path

from airflow.sdk import dag, task

HOME = Path(os.environ.get("PIPELINE_HOME", Path(__file__).resolve().parents[1]))
PYTHON = os.environ.get("PIPELINE_PYTHON", "python")
CONFIG = json.loads((HOME / "project" / "dag_config.json").read_text(encoding="utf-8"))


def run_step(name: str) -> None:
    subprocess.run([PYTHON, str(HOME / "scripts" / "run_pipeline.py"), name], check=True)


@dag(
    dag_id=f"dataforge_export_{CONFIG['pipeline_id']}",
    schedule=CONFIG["schedule"],
    start_date=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
    catchup=False,
    max_active_runs=1,
    tags=["dataforge"],
)
def exported_pipeline() -> None:
    @task
    def build() -> None:
        run_step("build")

    @task(retries=2, retry_delay=datetime.timedelta(minutes=1))
    def publish() -> None:
        run_step("publish")

    @task(retries=2, retry_delay=datetime.timedelta(minutes=1))
    def dashboard() -> None:
        run_step("dashboard")

    build() >> publish() >> dashboard()


exported_pipeline()
