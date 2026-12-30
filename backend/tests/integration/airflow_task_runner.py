"""Run dbt_build of the real DAG file with a stand-in for the Airflow SDK."""

import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any

DAG_FILE = Path(__file__).resolve().parents[3] / "airflow" / "dags" / "dataforge_pipelines.py"


def task(function: Any = None, **_: Any) -> Any:
    return function if function is not None else task


def main() -> None:
    config, batch_id, data_root = sys.argv[1:]
    sdk = types.ModuleType("airflow.sdk")
    exceptions = types.ModuleType("airflow.sdk.exceptions")
    vars(sdk).update(task=task, DAG=None)
    vars(exceptions).update(AirflowSkipException=RuntimeError)
    sys.modules.update({"airflow.sdk": sdk, "airflow.sdk.exceptions": exceptions})
    spec = importlib.util.spec_from_file_location("dataforge_pipelines", DAG_FILE)
    if spec is None or spec.loader is None:
        raise ImportError(DAG_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    vars(module)["DATA_ROOT"] = Path(data_root)
    module.dbt_build(json.loads(config), batch_id)


if __name__ == "__main__":
    main()
