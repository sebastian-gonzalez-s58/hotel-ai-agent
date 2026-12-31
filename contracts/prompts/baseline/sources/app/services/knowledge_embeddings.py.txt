"""Shared embedding space for the private document job and the query API."""
import logging
import math

from openai import APIError, APITimeoutError

from app.core.errors import AgentDependencyError, AgentModelError, AgentTimeoutError
from app.services.openai_client import get_openai_client
from app.services.telemetry_client import OpenAiTokenUsage

MODEL = "text-embedding-3-small"
DIMENSIONS = 512
logger = logging.getLogger("chatbotinn-agent.knowledge")


def embed_texts(texts: list[str], *, timeout: float = 7.0) -> tuple[list[list[float]], dict[str, int]]:
    if not texts or any(not isinstance(text, str) or not text.strip() for text in texts):
        raise ValueError("A non-empty text is required for each embedding")
    try:
        response = get_openai_client().with_options(timeout=timeout, max_retries=0).embeddings.create(
            model=MODEL, dimensions=DIMENSIONS, input=texts, encoding_format="float",
        )
    except APITimeoutError as exc:
        raise AgentTimeoutError("Knowledge embedding timed out") from exc
    except APIError as exc:
        raise AgentDependencyError("Knowledge embedding unavailable") from exc

    # Match every vector to its original page, even for out-of-order batches.
    rows = sorted(response.data, key=lambda row: row.index)
    if len(rows) != len(texts) or any(
        row.index != index or len(row.embedding) != DIMENSIONS or not any(row.embedding)
        or not all(math.isfinite(n) for n in row.embedding)
        for index, row in enumerate(rows)
    ):
        raise AgentModelError("Invalid embedding response")
    usage = OpenAiTokenUsage(input_tokens=response.usage.prompt_tokens,
                             total_tokens=response.usage.total_tokens).as_api_dict()
    logger.info("Knowledge embeddings model=%s count=%d tokens=%d", MODEL, len(rows), usage["totalTokens"])
    return [row.embedding for row in rows], usage
