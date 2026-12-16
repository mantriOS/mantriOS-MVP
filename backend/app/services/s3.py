import asyncio
import base64
from functools import lru_cache
import logging
import os
from pathlib import Path

import boto3
from botocore.exceptions import ClientError
from dotenv import load_dotenv

backend_dir = Path(__file__).resolve().parent.parent.parent
env_file = backend_dir / ".env"
load_dotenv(dotenv_path=env_file)
load_dotenv()

logger = logging.getLogger(__name__)

S3_BUCKET_NAME = os.getenv("S3_BUCKET_NAME", "mantrios-attachments-936854376330")
AWS_REGION = os.getenv("AWS_REGION", "ap-south-1")


@lru_cache(maxsize=1)
def get_s3_client():
    """Return a cached S3 client so botocore models and TCP/TLS pools are reused."""
    access_key = os.getenv("AWS_ACCESS_KEY_ID")
    secret_key = os.getenv("AWS_SECRET_ACCESS_KEY")
    profile = os.getenv("AWS_PROFILE")

    if access_key and secret_key:
        return boto3.client(
            "s3",
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=AWS_REGION,
        )
    elif profile:
        try:
            session = boto3.Session(profile_name=profile, region_name=AWS_REGION)
            return session.client("s3")
        except Exception as e:
            logger.warning("Failed to initialize S3 with profile %s: %s", profile, e)
    return boto3.client("s3", region_name=AWS_REGION)


async def upload_attachment_to_s3(
    petition_id: int,
    filename: str,
    content_type: str,
    data_base64: str
) -> str:
    """
    Uploads an attachment to S3 and returns its URL.
    """
    try:
        s3 = get_s3_client()
        raw_bytes = base64.b64decode(data_base64)
        object_key = get_attachment_s3_key(petition_id, filename)

        await asyncio.to_thread(
            s3.put_object,
            Bucket=S3_BUCKET_NAME,
            Key=object_key,
            Body=raw_bytes,
            ContentType=content_type,
        )

        s3_url = (
            f"https://{S3_BUCKET_NAME}.s3."
            f"{AWS_REGION}.amazonaws.com/{object_key}"
        )

        logger.info("Uploaded attachment to S3: %s", object_key)
        return s3_url

    except Exception as e:
        logger.error("Failed to upload to S3: %s", str(e))
        raise



def generate_presigned_attachment_url(
    s3_key: str,
    expiration: int = 300,
    content_type: str | None = None,
) -> str:
    """Generate a temporary URL for viewing a private S3 attachment."""

    try:
        s3 = get_s3_client()

        params = {
            "Bucket": S3_BUCKET_NAME,
            "Key": s3_key,
            "ResponseContentDisposition": "inline",
        }

        if content_type:
            params["ResponseContentType"] = content_type

        return s3.generate_presigned_url(
            ClientMethod="get_object",
            Params=params,
            ExpiresIn=expiration,
        )

    except ClientError as e:
        logger.error("Failed to generate pre-signed URL: %s", str(e))
        raise



async def upload_branding_asset_to_s3(category: str, filename: str, content_type: str, data_bytes: bytes) -> str:
    """
    Uploads email branding asset (header, footer, signature) to S3.
    category: 'header', 'footer', or 'signatures'
    Returns the public/accessible S3 URL.
    """
    try:
        s3 = get_s3_client()
        object_key = f"email-branding/{category}/{filename}"

        await asyncio.to_thread(
            s3.put_object,
            Bucket=S3_BUCKET_NAME,
            Key=object_key,
            Body=data_bytes,
            ContentType=content_type,
        )
        s3_url = f"https://{S3_BUCKET_NAME}.s3.{AWS_REGION}.amazonaws.com/{object_key}"
        logger.info("Uploaded branding asset to S3: %s", s3_url)
        return s3_url
    except Exception as e:
        logger.error("Failed to upload branding asset to S3: %s", str(e))
        raise

def get_attachment_s3_key(petition_id: int, filename: str) -> str:
    return f"petitions/{petition_id}/{filename}"