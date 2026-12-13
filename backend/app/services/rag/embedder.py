
import asyncio
import logging
import os
from typing import List, Literal
from dotenv import load_dotenv
import voyageai
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[3]
load_dotenv(BACKEND_DIR / ".env")

logger = logging.getLogger(__name__)

MODEL_NAME = "voyage-4-lite"
EMBEDDING_DIMENSIONS = 1024

_client = None


def get_voyage_client():
    global _client

    if _client is None:
        api_key = os.getenv("VOYAGE_API_KEY")

        if not api_key:
            raise ValueError("VOYAGE_API_KEY is not configured.")

        _client = voyageai.Client(api_key=api_key)

    return _client


def generate_embedding_sync(
    text: str,
    input_type: Literal["query", "document"] = "document",
) -> List[float]:

    if not text or not text.strip():
        raise ValueError("Text cannot be empty.")

    client = get_voyage_client()

    logger.info(
        "Generating %s embedding: model=%s, input_characters=%d",
        input_type,
        MODEL_NAME,
        len(text),
    )
    response = client.embed(
        texts=[text.strip()],
        model=MODEL_NAME,
        input_type=input_type,
    )

    embedding = response.embeddings[0]

    if len(embedding) != EMBEDDING_DIMENSIONS:
        raise RuntimeError(
            f"Expected {EMBEDDING_DIMENSIONS} dimensions, "
            f"received {len(embedding)}."
        )

    logger.info(
        "Generated %s embedding with %d dimensions using %s.",
        input_type,
        len(embedding),
        MODEL_NAME,
    )

    return embedding


async def generate_embedding(
    text: str,
    input_type: Literal["query", "document"] = "document",
) -> List[float]:

    return await asyncio.to_thread(
        generate_embedding_sync,
        text,
        input_type,
    )
