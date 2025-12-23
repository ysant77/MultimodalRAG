"""app.main

FastAPI application entry point.

Important design choice:
 - Database table creation runs on startup, not at import-time.
   This makes the module importable in test environments without
   requiring a running Postgres instance.
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from app.api import documents, chat
from app.core.config import settings
from app.db.session import Base, get_engine
from app.models import document, conversation
import os

app = FastAPI(
    title="Multimodal Document Chat System",
    description="PDF document processing and multimodal chat API",
    version="1.0.0",
)

@app.on_event("startup")
def _startup() -> None:
    """Create DB tables and required directories."""
    # Ensure models are imported so metadata is populated.
    _ = (document.Document, conversation.Conversation)
    Base.metadata.create_all(bind=get_engine())

    # Create upload directories
    os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
    os.makedirs(f"{settings.UPLOAD_DIR}/documents", exist_ok=True)
    os.makedirs(f"{settings.UPLOAD_DIR}/images", exist_ok=True)
    os.makedirs(f"{settings.UPLOAD_DIR}/tables", exist_ok=True)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static files for serving uploaded images and tables
app.mount("/uploads", StaticFiles(directory=settings.UPLOAD_DIR), name="uploads")

# Include routers
app.include_router(documents.router, prefix="/api/documents", tags=["Documents"])
app.include_router(chat.router, prefix="/api/chat", tags=["Chat"])


@app.get("/")
async def root():
    return {
        "message": "Multimodal Document Chat API",
        "version": "1.0.0",
        "docs": "/docs"
    }


@app.get("/health")
async def health_check():
    return {"status": "healthy"}
