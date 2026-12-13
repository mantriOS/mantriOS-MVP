
import logging
import re
from typing import Any, Dict

from app.services.rag.embedder import generate_embedding
from app.services.supabase import (
    search_similar_petitions,
    get_historical_decisions,
)


logger = logging.getLogger(__name__)

DEFAULT_TOP_K = 5
MAX_LOG_PREVIEW_CHARS = 320


def _retrieval_log_preview(text: str) -> str:
    """Make a short, single-line preview and mask common sensitive identifiers."""

    preview = " ".join(text.split())
    preview = re.sub(
        r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b",
        "[email]",
        preview,
        flags=re.IGNORECASE,
    )
    preview = re.sub(r"\b\d{8,18}\b", "[number]", preview)
    preview = re.sub(
        r"(?<!\d)(?:\+?91[ -]?)?[6-9]\d{9}(?!\d)",
        "[phone]",
        preview,
    )
    if len(preview) > MAX_LOG_PREVIEW_CHARS:
        preview = preview[:MAX_LOG_PREVIEW_CHARS].rsplit(" ", 1)[0] + "…"
    return preview


async def retrieve_historical_context(
    canonical_text: str,
    top_k: int = DEFAULT_TOP_K,
) -> list[Dict[str, Any]]:
    """
    Retrieve similar historical petitions and their decisions.

    Steps:
    1. Generate query embedding.
    2. Search similar petitions using pgvector.
    3. Fetch AI analyses and officer overrides.
    4. Combine the results into historical context.
    """

    if not canonical_text or not canonical_text.strip():
        raise ValueError("Canonical text cannot be empty.")

    top_k = min(max(top_k, 1), DEFAULT_TOP_K)

    # Step 1: Generate query embedding.
    query_embedding = await generate_embedding(
        canonical_text,
        input_type="query",
    )

    # Step 2: Find similar historical petitions.
    similar_petitions = await search_similar_petitions(
        embedding=query_embedding,
        top_k=top_k,
    )

    if not similar_petitions:
        logger.info("No similar historical petitions found.")
        return []

    # Step 3: Extract petition IDs.
    petition_ids = [
        item["petition_id"]
        for item in similar_petitions
    ]

    # Step 4: Fetch historical decisions.
    decisions = await get_historical_decisions(petition_ids)

    # Step 5: Combine similarity results and decisions.
    historical_context = []

    for item in similar_petitions:
        petition_id = item["petition_id"]
        decision = decisions.get(petition_id, {})

        historical_context.append({
            "petition_id": petition_id,
            "canonical_text": item["canonical_text"],
            "similarity": item["similarity"],
            "ai_analysis": decision.get("ai_analysis"),
            "officer_override": decision.get("officer_override"),
            "final_decision": decision.get("final_decision"),
            "decision_source": decision.get("decision_source"),
        })

    logger.info(
        "Retrieved %d historical petitions.",
        len(historical_context),
    )
    for item in historical_context:
        logger.info(
            "RAG retrieved petition: petition_id=%s, similarity=%.4f, text_preview=%r",
            item["petition_id"],
            float(item["similarity"]),
            _retrieval_log_preview(item["canonical_text"]),
        )

    return historical_context
