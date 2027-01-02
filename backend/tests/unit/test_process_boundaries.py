"""Workers hold the sandbox and the warehouse, so they never load the code that calls the LLM."""

import json
import subprocess
import sys

import pytest

LIST_MODULES = """
import importlib, json, sys
importlib.import_module(sys.argv[1])
print(json.dumps(sorted(sys.modules)))
"""


@pytest.mark.parametrize("entry", ["worker.main", "worker.publisher_main"])
def test_workers_load_neither_the_graph_nor_the_agents(entry: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", LIST_MODULES, entry], capture_output=True, text=True, check=True
    )
    loaded = set(json.loads(result.stdout))
    assert entry in loaded
    agents = {name for name in loaded if name.startswith("app.agents.")}
    assert agents <= {"app.agents.schemas"}
    assert not {"app.graph", "google.genai", "langgraph"} & loaded
