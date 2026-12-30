"""Example retrieval against a real Qdrant with a deterministic stand-in for the embeddings."""

import hashlib
import os
import uuid

import pytest
from qdrant_client import AsyncQdrantClient

from app.agents.schemas import GeneratedFile
from app.codegen.guard import check_generated_files
from app.retrieval.store import (
    EVALUATION_DATASETS,
    ExampleStore,
    PipelineExample,
    dataset_family,
    load_examples,
)

QDRANT_URL = os.environ.get("DATAFORGE_TEST_QDRANT_URL", "")
DIMENSIONS = 256
needs_qdrant = pytest.mark.skipif(not QDRANT_URL, reason="DATAFORGE_TEST_QDRANT_URL is not set")


async def embed_words(texts: list[str]) -> list[list[float]]:
    vectors = []
    for text in texts:
        vector = [0.0] * DIMENSIONS
        for word in text.lower().split():
            vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % DIMENSIONS] += 1.0
        vectors.append(vector)
    return vectors


def test_examples_pass_the_guard_and_never_come_from_evaluation_data() -> None:
    examples = load_examples()
    assert len({example.example_id for example in examples}) == len(examples)
    for example in examples:
        assert dataset_family(example.dataset) not in EVALUATION_DATASETS
        layer = "silver" if "silver" in example.example_id else "mart"
        file = GeneratedFile(path=f"models/{layer}/example.sql", content=example.model_sql)
        assert check_generated_files([file]) == [], example.example_id


@pytest.mark.parametrize("dataset", ["oulad", "OULAD-2014", "tpch_sf0_1", "olist"])
async def test_evaluation_datasets_are_refused(dataset: str) -> None:
    leaked = load_examples()[0].model_copy(update={"dataset": dataset})
    store = ExampleStore(AsyncQdrantClient(":memory:"), "leak", "words", embed_words)
    with pytest.raises(ValueError, match="cannot become examples"):
        await store.index([leaked])


@needs_qdrant
@pytest.mark.integration
async def test_nearest_examples_exclude_the_measured_dataset_and_task() -> None:
    examples = load_examples()
    client = AsyncQdrantClient(url=QDRANT_URL)
    store = ExampleStore(client, f"test_{uuid.uuid4().hex}", "words", embed_words)
    try:
        wanted: PipelineExample = next(item for item in examples if item.dataset == "bikeshare")
        found = await store.search(examples, wanted.description, 3)
        assert found[0] == wanted
        assert len(found) == 3
        no_dataset = await store.search(
            examples, wanted.description, len(examples), ["bikeshare_v2"]
        )
        assert "bikeshare" not in {item.dataset for item in no_dataset}
        no_task = await store.search(
            examples, wanted.description, len(examples), exclude_tasks=[wanted.task_id]
        )
        assert wanted.task_id not in {item.task_id for item in no_task}
        assert len(no_task) == 6
    finally:
        await client.delete_collection(store.collection(examples))
        await client.close()
