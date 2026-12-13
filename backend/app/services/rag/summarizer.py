
import asyncio
import json
import logging
import os
from typing import Any, Dict, List, Optional
from pathlib import Path

from app.schemas.email_webhook import EmailAttachment
from app.services.bedrock import (
    DEFAULT_BEDROCK_MODEL_ID,
    _invoke_bedrock_sync,
    _invoke_bedrock_with_api_key,
    build_attachment_blocks,
    _clean_json_text,
)

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / "canonical_prompt.txt"
CANONICALIZATION_PROMPT = PROMPT_PATH.read_text(encoding="utf-8")

def validate_canonical_data(data: Dict[str, Any]) -> None:
    """Validate the required canonical JSON structure."""

    required_keys = [
        "issue",
        "location",
        "problem_description",
        "requested_action",
        "affected_people",
        "urgency_indicators",
        "departments_mentioned",
        "dates_and_references",
        "supporting_evidence",
        "original_language",
    ]

    for key in required_keys:
        if key not in data:
            raise ValueError(
                f"Missing canonical JSON field: {key}"
            )

    if not isinstance(data["location"], dict):
        raise ValueError("'location' must be a JSON object.")

    location_keys = [
        "address",
        "ward",
        "village",
        "municipality",
        "district",
        "state",
    ]

    for key in location_keys:
        if key not in data["location"]:
            raise ValueError(
                f"Missing location field: {key}"
            )

    list_fields = [
        "urgency_indicators",
        "departments_mentioned",
        "dates_and_references",
        "supporting_evidence",
    ]

    for key in list_fields:
        if not isinstance(data[key], list):
            raise ValueError(
                f"'{key}' must be a JSON array."
            )

    if not isinstance(data.get("documents"), list):
        raise ValueError("Canonical data must contain a documents list.")

    for document in data["documents"]:
        required_document_fields = {
            "filename",
            "document_type",
            "document_summary",
            "relevant_information",
            "readability",
        }

        if not isinstance(document, dict):
            raise ValueError("Each document entry must be an object.")

        if not required_document_fields.issubset(document.keys()):
            raise ValueError("Document entry is missing required fields.")

        if document["readability"] not in {
            "readable",
            "partially_readable",
            "unreadable",
        }:
            raise ValueError("Invalid document readability value.")


def canonical_json_to_text(data: Dict[str, Any]) -> str:
    """Convert canonical JSON into deterministic embedding text."""
    
    location = data.get("location", {})

    parts = [
        f"Issue: {data.get('issue', '')}",
        f"Address: {location.get('address') or 'Not specified'}",
        f"Ward: {location.get('ward') or 'Not specified'}",
        f"Village: {location.get('village') or 'Not specified'}",
        f"Municipality: {location.get('municipality') or 'Not specified'}",
        f"District: {location.get('district') or 'Not specified'}",
        f"State: {location.get('state') or 'Not specified'}",
        f"Problem Description: {data.get('problem_description', '')}",
        f"Requested Action: {data.get('requested_action', '')}",
        f"Affected People: {data.get('affected_people', '')}",
        f"Urgency Indicators: {', '.join(data.get('urgency_indicators', []))}",
        f"Departments Mentioned: {', '.join(data.get('departments_mentioned', []))}",
        f"Dates and References: {', '.join(data.get('dates_and_references', []))}",
        f"Supporting Evidence: {', '.join(data.get('supporting_evidence', []))}",
        f"Original Language: {data.get('original_language', '')}",
    ]

    documents = data.get("documents", [])

    if documents:
        parts.append("Attached Documents:")

        for index, document in enumerate(documents, start=1):
            parts.extend([
                f"Document {index}:",
                f"Filename: {document.get('filename', 'Unknown')}",
                f"Document Type: {document.get('document_type', 'Unknown')}",
                f"Document Summary: {document.get('document_summary', '')}",
                f"Relevant Information: {document.get('relevant_information', '')}",
                f"Readability: {document.get('readability', 'Unknown')}",
            ])

    return "\n".join(parts)


async def generate_canonical_representation(
    subject: str,
    body: str,
    attachments: Optional[List[EmailAttachment]] = None,
) -> Dict[str, Any]:
    """
    Generate structured canonical JSON and canonical text
    using Gemma 3 27B.
    """

    if not subject and not body and not attachments:
        raise ValueError(
            "Petition must contain email content or attachments."
        )

    model_id = os.getenv(
        "BEDROCK_MODEL_ID",
        DEFAULT_BEDROCK_MODEL_ID,
    )

    region = os.getenv("AWS_REGION", "ap-south-1")
    api_key = os.getenv("BEDROCK_API_KEY")

    email_content = f"""
EMAIL SUBJECT:
{subject or "Not provided"}

EMAIL BODY:
{body or "Not provided"}

Analyze all attached documents and images as part of this petition.
"""

    content_blocks = [
        {
            "text": (
                CANONICALIZATION_PROMPT
                + "\n\n"
                + email_content
            )
        }
    ]

    content_blocks.extend(
        build_attachment_blocks(attachments)
    )

    logger.info(
        "Calling Bedrock for canonicalization: model=%s, attachments=%d",
        model_id,
        len(attachments or []),
    )

    if api_key and api_key.strip():
        raw_response = await _invoke_bedrock_with_api_key(
            api_key.strip(),
            model_id,
            content_blocks,
            region,
        )
    else:
        raw_response = await asyncio.to_thread(
            _invoke_bedrock_sync,
            model_id,
            content_blocks,
        )

    try:
        cleaned_response = _clean_json_text(raw_response)
        canonical_data = json.loads(cleaned_response)

        validate_canonical_data(canonical_data)

    except (json.JSONDecodeError, ValueError, TypeError) as error:
        logger.exception("Invalid canonical JSON returned by Gemma.")
        raise ValueError(
            "Failed to generate valid canonical representation."
        ) from error

    canonical_text = canonical_json_to_text(canonical_data)

    if not canonical_text.strip():
        raise ValueError("Generated canonical text is empty.")

    logger.info(
        "Canonical text generated: characters=%d, documents=%d",
        len(canonical_text),
        len(canonical_data.get("documents", [])),
    )

    return {
        "canonical_data": canonical_data,
        "canonical_text": canonical_text,
    }
