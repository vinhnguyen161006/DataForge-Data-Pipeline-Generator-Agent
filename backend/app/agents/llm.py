import json
from dataclasses import dataclass, field
from typing import Any, TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

GEMINI_TIMEOUT_MS = 600_000


def gemini_client(api_key: str) -> genai.Client:
    """Bound every request, because the SDK waits forever by default and a run holds its lock."""
    return genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=GEMINI_TIMEOUT_MS))


def inline_schema(node: Any, definitions: dict[str, Any]) -> Any:
    """Replace every `$ref` by its definition; the agent schemas are not recursive.

    Some Gemini-compatible gateways ignore `$ref` and then force answers of the wrong shape.
    """
    if isinstance(node, list):
        return [inline_schema(item, definitions) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        target = definitions[node["$ref"].rpartition("/")[2]]
        node = {**target, **{key: value for key, value in node.items() if key != "$ref"}}
    return {key: inline_schema(value, definitions) for key, value in node.items() if key != "$defs"}


@dataclass
class TokenCall:
    model: str
    prompt_tokens: int | None
    output_tokens: int | None
    validation_passed: bool


@dataclass
class TokenUsage:
    prompt_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    history: list[TokenCall] = field(default_factory=list)


@dataclass
class StructuredLLM:
    api_key: str
    model: str
    max_validation_retries: int = 2
    usage: TokenUsage = field(default_factory=TokenUsage)

    async def generate(self, *, system: str, prompt: str, schema: type[T]) -> T:
        """Generate validated JSON with bounded retries and token accounting.

        The schema is also written into the instructions, because a compatible gateway may
        accept `response_json_schema` without enforcing it.
        """
        if self.max_validation_retries < 0:
            raise ValueError("max_validation_retries must be non-negative.")

        current_prompt = prompt
        full_schema = schema.model_json_schema()
        json_schema = inline_schema(full_schema, full_schema.get("$defs", {}))
        instructions = (
            f"{system}\n\nReturn one JSON object that matches this JSON Schema, with every "
            f"required field and no other field names:\n{json.dumps(full_schema)}"
        )

        async with gemini_client(self.api_key).aio as client:
            for attempt in range(self.max_validation_retries + 1):
                self.usage.calls += 1

                response = await client.models.generate_content(
                    model=self.model,
                    contents=current_prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=instructions,
                        response_mime_type="application/json",
                        response_json_schema=json_schema,
                        automatic_function_calling=types.AutomaticFunctionCallingConfig(
                            disable=True
                        ),
                    ),
                )

                metadata = response.usage_metadata

                prompt_tokens = metadata.prompt_token_count if metadata is not None else None
                output_tokens = metadata.candidates_token_count if metadata is not None else None

                self.usage.prompt_tokens += prompt_tokens or 0
                self.usage.output_tokens += output_tokens or 0

                call_usage = TokenCall(
                    model=self.model,
                    prompt_tokens=prompt_tokens,
                    output_tokens=output_tokens,
                    validation_passed=False,
                )
                self.usage.history.append(call_usage)

                try:
                    result = schema.model_validate_json(response.text or "")
                except ValidationError as error:
                    if attempt == self.max_validation_retries:
                        raise

                    validation_errors = error.json(
                        include_input=False,
                        include_url=False,
                    )
                    current_prompt = (
                        f"{prompt}\n\n"
                        f"Your previous response was:\n{response.text or ''}\n\n"
                        "It failed schema validation.\n"
                        f"Validation errors: {validation_errors}\n"
                        "Return a corrected JSON response matching the schema."
                    )
                else:
                    call_usage.validation_passed = True
                    return result

        raise RuntimeError("No generation attempt was made.")
