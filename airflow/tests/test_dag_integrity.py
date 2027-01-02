"""Load the real DAG file with the real Airflow; run inside the Airflow image."""

import json
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import pytest
from airflow.dag_processing.dagbag import DagBag
from airflow.sdk.exceptions import AirflowSkipException

DAG_FILE = Path(__file__).resolve().parents[1] / "dags" / "dataforge_pipelines.py"


def write_config(root: Path, **changes: Any) -> dict[str, Any]:
    project_id = str(uuid.uuid4())
    config = {
        "pipeline_id": f"sales-{project_id[:8]}",
        "project_id": project_id,
        "code_version_id": str(uuid.uuid4()),
        "schedule": "@daily",
        "required_files": ["orders.csv"],
        "schema_fingerprint": "0" * 64,
        "dbt_threads": 2,
        **changes,
    }
    pointer = root / "projects" / project_id / "approved" / "dag_config.json"
    pointer.parent.mkdir(parents=True)
    pointer.write_text(json.dumps(config), encoding="utf-8")
    return config


@pytest.fixture
def load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("DATAFORGE_DATA_ROOT", str(tmp_path))

    def load_bag() -> DagBag:
        return DagBag(str(DAG_FILE))

    return load_bag


def test_dagbag_has_no_import_errors(tmp_path: Path, load: Any) -> None:
    config = write_config(tmp_path)
    bag = load()
    assert bag.import_errors == {}
    dag = bag.dags[f"dataforge_{config['pipeline_id']}"]
    assert dag.max_active_runs == 1
    assert dag.catchup is False
    order = {task.task_id: task.downstream_task_ids for task in dag.tasks}
    assert order == {"find_batch": {"dbt_build"}, "dbt_build": {"publish"}, "publish": set()}


def test_dagbag_is_empty_without_published_pipelines(load: Any) -> None:
    bag = load()
    assert (bag.import_errors, bag.dags) == ({}, {})


@pytest.mark.parametrize(
    "broken",
    [
        {"code_version_id": "../../etc"},
        {"pipeline_id": "a b"},
        {"project_id": str(uuid.uuid4())},
        {"code_version_id": None},
    ],
)
def test_invalid_config_is_skipped(tmp_path: Path, load: Any, broken: dict[str, Any]) -> None:
    valid = write_config(tmp_path)
    pointer = tmp_path / "projects" / str(uuid.uuid4()) / "approved" / "dag_config.json"
    pointer.parent.mkdir(parents=True)
    pointer.write_text(
        json.dumps({**valid, "project_id": pointer.parents[1].name, **broken}), encoding="utf-8"
    )
    bag = load()
    assert bag.import_errors == {}
    assert list(bag.dags) == [f"dataforge_{valid['pipeline_id']}"]


@pytest.mark.parametrize(
    ("answer", "error"),
    [({"status": "none"}, AirflowSkipException), ({"status": "schema_changed"}, RuntimeError)],
)
def test_runs_stop_without_a_usable_batch(
    tmp_path: Path,
    load: Any,
    monkeypatch: pytest.MonkeyPatch,
    answer: dict[str, str],
    error: type[Exception],
) -> None:
    config = write_config(tmp_path)
    dag = load().dags[f"dataforge_{config['pipeline_id']}"]
    find_batch = dag.get_task("find_batch").python_callable

    class Response:
        def __enter__(self) -> "Response":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(answer).encode()

    monkeypatch.setattr(urllib.request, "urlopen", lambda *_, **__: Response())
    with pytest.raises(error):
        find_batch(config)
