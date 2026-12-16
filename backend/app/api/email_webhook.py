import asyncio
from fastapi import APIRouter, HTTPException
import logging

from app.schemas.email_webhook import EmailRequest
from app.services.bedrock import classify_with_rag
from app.services import supabase as db
from app.services.s3 import get_attachment_s3_key, upload_attachment_to_s3
from app.services.rag.summarizer import generate_canonical_representation
from app.services.rag.retriever import retrieve_historical_context
from app.services.rag.embedder import generate_embedding

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/email_webhook",
    tags=["Email Webhook"],
)

@router.get("/process-email")
async def home():
    return {"status": "ok"}


@router.post("/process-email", summary="Receive email from Lambda/Webhook and process it")
async def process_email(request: EmailRequest):
    """
    Entry point for new emails forwarded by AWS Lambda poller.

    Flow:
    1. Insert raw petition into `petitions` table with status='pending'.
    2. Upload any attachments to AWS S3.
    3. Canonicalize the email and attachments, retrieve similar petitions, and classify with Bedrock.
    4. Insert AI results into `analysis` and index the canonical representation.
    5. Update petition status to 'analysed'.
    6. Return the classification including the petition_id for traceability.
    """

    logger.info(
        "Petition pipeline started: attachments=%d",
        len(request.attachments),
    )

    # ── Step 1: Log petition to DB ──────────────────────────────────────────
    try:
        petition_id = await db.insert_petition(
            subject=request.subject,
            body=request.body,
            status="pending",
        )
        logger.info("Petition created: id=%s, subject=%r", petition_id, request.subject)
    except Exception as e:
        logger.error("Failed to insert petition into DB: %s", e)
        raise HTTPException(
            status_code=500,
            detail=f"Database error while saving petition: {str(e)}",
        )

    # ── Step 1.5: Process Attachments and upload to S3 ───────────────────────
    try:
        attachments_with_data = [att for att in request.attachments if att.data_base64]
        if attachments_with_data:
            s3_urls = await asyncio.gather(
                *(
                    upload_attachment_to_s3(
                        petition_id=petition_id,
                        filename=att.filename,
                        content_type=att.content_type,
                        data_base64=att.data_base64,
                    )
                    for att in attachments_with_data
                )
            )
            doc_rows = []
            for att, s3_url in zip(attachments_with_data, s3_urls):
                att.s3_url = s3_url
                doc_rows.append(
                    {
                        "petition_id": petition_id,
                        "filename": att.filename,
                        "document_type": "other",
                        "document_summary": "Original attachment received with the petition email.",
                        "relevant_information": "",
                        "readability": "not_assessed",
                        "s3_key": get_attachment_s3_key(petition_id, att.filename),
                        "mime_type": att.content_type,
                        "file_size_bytes": att.size_bytes,
                    }
                )
            await db.insert_petition_documents(doc_rows)
    except Exception as e:
        logger.error("Failed to upload attachments to S3 for petition_id=%s: %s", petition_id, e)
        # Continue even if S3 upload fails, or fail the request depending on requirements.
        # Let's fail so the Lambda doesn't mark the email as processed if attachments fail.
        raise HTTPException(status_code=500, detail=f"Failed to process attachments: {str(e)}")

    logger.info(
        "Attachment processing complete: petition_id=%s, attachments=%d",
        petition_id,
        len(request.attachments),
    )

    # ── Step 2: AI Analysis ──────────────────────────────────────────────────
    try:
        logger.info("Generating canonical representation: petition_id=%s", petition_id)
        canonical = await generate_canonical_representation(
            subject=request.subject,
            body=request.body,
            attachments=request.attachments,
        )
        logger.info(
            "Canonicalized petition text generated: petition_id=%s, documents=%d, characters=%d",
            petition_id,
            len(canonical["canonical_data"].get("documents", [])),
            len(canonical["canonical_text"]),
        )

        logger.info("Retrieving similar petitions: petition_id=%s", petition_id)
        historical_context = await retrieve_historical_context(
            canonical_text=canonical["canonical_text"],
        )
        logger.info(
            "Similar petition retrieval complete: petition_id=%s, matches=%d",
            petition_id,
            len(historical_context),
        )

        logger.info(
            "Gemma classification started: petition_id=%s, historical_examples=%d",
            petition_id,
            len(historical_context),
        )
        result = await classify_with_rag(
            canonical_text=canonical["canonical_text"],
            historical_context=historical_context,
        )
        logger.info(
            "Bedrock analysis done: petition_id=%s, department=%s, priority=%s",
            petition_id,
            result.get("department_code"),
            result.get("priority"),
        )
        logger.info(
            "Gemma classification complete: petition_id=%s, confidence=%s",
            petition_id,
            result.get("confidence"),
        )
    except Exception as e:
        try:
            await db.update_petition_status(petition_id, "analysis_failed")
        except Exception:
            pass
        logger.error("Bedrock analysis failed for petition_id=%s: %s", petition_id, e)
        raise HTTPException(
            status_code=500,
            detail=f"Bedrock processing failed: {str(e)}",
        )

    # ── Step 3: Log analysis results to DB ──────────────────────────────────
    try:
        analysis_id = await db.insert_analysis(
            petition_id=petition_id,
            summary=result["summary"],
            department_code=result["department_code"],
            priority=result["priority"],
            confidence=float(result["confidence"]),
            reason=result["reason"],
        )
        logger.info("Analysis logged: analysis_id=%s, petition_id=%s", analysis_id, petition_id)
    except Exception as e:
        logger.error("Failed to insert analysis for petition_id=%s: %s", petition_id, e)
        raise HTTPException(
            status_code=500,
            detail=f"Database error while saving analysis: {str(e)}",
        )

    # Index separately so an embedding outage does not label a successful
    # classification as failed. A later reindex can recover skipped vectors.
    try:
        logger.info("Generating petition embedding: petition_id=%s", petition_id)
        embedding = await generate_embedding(
            canonical["canonical_text"],
            input_type="document",
        )
        await db.upsert_petition_embedding(
            petition_id=petition_id,
            canonical_text=canonical["canonical_text"],
            embedding=embedding,
        )
        logger.info("Petition embedding stored: petition_id=%s", petition_id)
    except Exception:
        logger.exception(
            "Could not index petition %s for future RAG retrieval",
            petition_id,
        )

    # ── Step 4: Mark petition as analysed ───────────────────────────────────
    try:
        await db.update_petition_status(petition_id, "analysed")
        logger.info("Petition marked analysed: petition_id=%s", petition_id)
    except Exception as e:
        logger.warning("Could not update petition status for id=%s: %s", petition_id, e)

    # ── Step 5: Return enriched response ────────────────────────────────────
    logger.info("Petition pipeline complete: petition_id=%s", petition_id)
    return {
        "petition_id": petition_id,
        "analysis_id": analysis_id,
        **result,
    }
