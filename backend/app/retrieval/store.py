"""Few-shot examples for Codegen: request descriptions paired with dbt models, in Qdrant."""

import hashlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import Any

from pydantic import BaseModel, TypeAdapter
from qdrant_client import AsyncQdrantClient, models

from app.agents.llm import gemini_client
from app.agents.schemas import DataDesign
from app.core.config import ApiSettings

logger = logging.getLogger(__name__)

EXAMPLES_PATH = Path(__file__).with_name("examples.json")
EVALUATION_DATASETS = frozenset({"oulad", "olist", "tpch"})
POINT_NAMESPACE = uuid.UUID("6f0c8f0e-6d1b-4c55-9a53-0b6a1f6f2a11")
QDRANT_TIMEOUT_SECONDS = 10

Embedder = Callable[[list[str]], Awaitable[list[list[float]]]]


class PipelineExample(BaseModel):
    example_id: str
    source: str
    dataset: str
    task_id: str
    description: str
    model_sql: str


def load_examples(path: Path = EXAMPLES_PATH) -> list[PipelineExample]:
    return TypeAdapter(list[PipelineExample]).validate_json(path.read_bytes())


def dataset_family(dataset: str) -> str:
    """Reduce a dataset to its family, so scale factors and variants count as one."""
    return dataset.lower().replace("-", "_").split("_")[0]


def gemini_embedder(api_key: str, model: str) -> Embedder:
    async def embed(texts: list[str]) -> list[list[float]]:
        async with gemini_client(api_key).aio as client:
            vectors = []
            for text in texts:
                response = await client.models.embed_content(model=model, contents=text)
                if not response.embeddings or not response.embeddings[0].values:
                    raise RuntimeError("The embedding model returned no vector")
                vectors.append(response.embeddings[0].values)
        return vectors

    return embed


class ExampleStore:
    """One collection per embedding model and example set, so neither can go stale."""

    def __init__(self, client: AsyncQdrantClient, collection: str, model: str, embed: Embedder):
        self.client = client
        self.prefix = f"{collection}_{model}"
        self.embed = embed

    def collection(self, examples: list[PipelineExample]) -> str:
        content = json.dumps([example.model_dump() for example in examples], sort_keys=True)
        return f"{self.prefix}_{hashlib.sha256(content.encode()).hexdigest()[:12]}"

    async def index(self, examples: list[PipelineExample]) -> str:
        """Embed the examples once; evaluation datasets are refused, never just filtered."""
        leaked = sorted(
            example.example_id
            for example in examples
            if dataset_family(example.dataset) in EVALUATION_DATASETS
        )
        if leaked:
            raise ValueError(f"Evaluation data cannot become examples: {', '.join(leaked)}")
        name = self.collection(examples)
        exists = await self.client.collection_exists(name)
        if exists and (await self.client.count(name)).count == len(examples):
            return name
        vectors = await self.embed([example.description for example in examples])
        if not exists:
            await self.client.create_collection(
                name,
                vectors_config=models.VectorParams(
                    size=len(vectors[0]), distance=models.Distance.COSINE
                ),
            )
        await self.client.upsert(
            name,
            points=[
                models.PointStruct(
                    id=str(uuid.uuid5(POINT_NAMESPACE, example.example_id)),
                    vector=vector,
                    payload={**example.model_dump(), "family": dataset_family(example.dataset)},
                )
                for example, vector in zip(examples, vectors, strict=True)
            ],
            wait=True,
        )
        return name

    async def search(
        self,
        examples: list[PipelineExample],
        description: str,
        top_k: int,
        exclude_datasets: list[str] | None = None,
        exclude_tasks: list[str] | None = None,
    ) -> list[PipelineExample]:
        """Return the nearest examples, without the dataset or the task being measured."""
        name = await self.index(examples)
        [vector] = await self.embed([description])
        families = sorted({dataset_family(item) for item in exclude_datasets or []})
        excluded: list[models.Condition] = [
            models.FieldCondition(key="family", match=models.MatchAny(any=families)),
            models.FieldCondition(key="task_id", match=models.MatchAny(any=exclude_tasks or [])),
        ]
        found = await self.client.query_points(
            name,
            query=vector,
            limit=top_k,
            query_filter=models.Filter(must_not=excluded),
            with_payload=True,
        )
        return [PipelineExample.model_validate(point.payload) for point in found.points]


def describe_design(design: DataDesign) -> str:
    """Describe the wanted models in business terms, without table data."""
    lines = [f"Fact {fact.name}: {fact.grain}" for fact in design.facts]
    lines += [f"Dimension {item.name}: {', '.join(item.attributes)}" for item in design.dimensions]
    lines += [f"Metric {metric.name}: {metric.definition}" for metric in design.metrics]
    lines += [f"Cleaning: {rule.action} when {rule.condition}" for rule in design.cleaning_rules]
    return "\n".join(lines)


def make_example_finder(
    settings: ApiSettings, exclude_datasets: list[str] | None = None
) -> Callable[[DataDesign], Coroutine[Any, Any, list[str]]]:
    """Examples only help Codegen, so a missing key or Qdrant means none, not a failed run."""
    key = settings.gemini_api_key.get_secret_value()

    async def find_examples(design: DataDesign, /) -> list[str]:
        if not key or settings.retrieval_top_k < 1:
            return []
        client = AsyncQdrantClient(url=settings.qdrant_url, timeout=QDRANT_TIMEOUT_SECONDS)
        store = ExampleStore(
            client,
            settings.qdrant_collection,
            settings.gemini_embedding_model,
            gemini_embedder(key, settings.gemini_embedding_model),
        )
        try:
            examples = await store.search(
                load_examples(),
                describe_design(design),
                settings.retrieval_top_k,
                exclude_datasets,
            )
        except Exception:
            logger.exception("example retrieval failed; generating without examples")
            return []
        finally:
            await client.close()
        return [f"{example.description}\n\n{example.model_sql}" for example in examples]

    return find_examples
