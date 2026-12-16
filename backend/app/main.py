import os
import logging

log_level_name = os.getenv("LOG_LEVEL", "INFO").upper()
log_level = getattr(logging, log_level_name, logging.INFO)
logging.basicConfig(
    level=log_level,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
# Gunicorn may install handlers before importing this module, in which case
# basicConfig leaves the existing handlers in place. Set the root level either way.
logging.getLogger().setLevel(log_level)

from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from pathlib import Path
from dotenv import load_dotenv

# Ensure backend/.env is reliably loaded regardless of current working directory
backend_dir = Path(__file__).resolve().parent.parent
env_file = backend_dir / ".env"
load_dotenv(dotenv_path=env_file)
load_dotenv()


from app.api.email_webhook import router as email_webhook_router
from app.api.petitions import router as petitions_router
from app.api.email_branding import router as email_branding_router
from app.services import bedrock as bedrock_service
from app.services import supabase as supabase_service


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    await supabase_service.close_http_client()
    await bedrock_service.close_http_client()


app = FastAPI(
    title="AI Petition Processing System",
    description="FastAPI service for processing citizen petitions via Zapier & Gemini AI",
    version="1.0.0",
    lifespan=lifespan,
)

frontend_origins = [
    origin.strip()
    for origin in os.getenv(
        "FRONTEND_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,https://mantrios-mvp.vercel.app",
    ).split(",")
    if origin.strip()
]
app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(
    CORSMiddleware,
    allow_origins=frontend_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)

app.include_router(email_webhook_router)
app.include_router(petitions_router)
app.include_router(email_branding_router)

