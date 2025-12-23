"""
Chat API endpoints
"""
from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session
from pydantic import BaseModel
from typing import List, Optional
from app.db.session import get_db, SessionLocal, get_engine
from app.models.conversation import Conversation, Message
from app.services.chat_engine import ChatEngine

router = APIRouter()


class ChatRequest(BaseModel):
    message: str
    conversation_id: Optional[int] = None
    document_id: Optional[int] = None


class ChatResponse(BaseModel):
    conversation_id: int
    message_id: int
    answer: str
    sources: List[dict]
    processing_time: float


class ConversationCreateRequest(BaseModel):
    """Create a conversation explicitly (used by the WS-first frontend)."""

    title: Optional[str] = None
    document_id: Optional[int] = None




@router.get("/search")
async def global_search(q: str, k: int = 5, db: Session = Depends(get_db)):
    """Multi-document similarity search (bonus).

    This is a lightweight endpoint primarily used for evaluation/debugging.
    It searches across *all* documents unless `document_id` is specified.
    """
    engine = ChatEngine(db)
    # Reuse ChatEngine retrieval for consistent chunk formatting
    results = await engine.vector_store.search_similar(query=q, document_id=None, k=k)
    return {"query": q, "k": k, "results": results}


@router.post("/conversations")
async def create_conversation(req: ConversationCreateRequest, db: Session = Depends(get_db)):
    """Create a new conversation and return its id.

    This endpoint exists primarily to support a WebSocket-first UI which
    needs a conversation id before it can connect.
    """
    title = (req.title or "New conversation").strip()[:100]
    conversation = Conversation(title=title, document_id=req.document_id)
    db.add(conversation)
    db.commit()
    db.refresh(conversation)
    return {"conversation_id": conversation.id}
@router.post("")
async def send_message(
    request: ChatRequest,
    db: Session = Depends(get_db)
) -> ChatResponse:
    """
    Send a chat message and get a response
    
    This endpoint:
    1. Creates or retrieves conversation
    2. Saves user message
    3. Processes message with ChatEngine (RAG + multimodal)
    4. Saves assistant response
    5. Returns answer with sources (text, images, tables)
    """
    # Create or get conversation
    if request.conversation_id:
        conversation = db.query(Conversation).filter(
            Conversation.id == request.conversation_id
        ).first()
        if not conversation:
            raise HTTPException(status_code=404, detail="Conversation not found")
    else:
        conversation = Conversation(
            title=request.message[:50],  # First 50 chars as title
            document_id=request.document_id
        )
        db.add(conversation)
        db.commit()
        db.refresh(conversation)
    
    # Process message with ChatEngine (handles persistence + multi-turn)
    chat_engine = ChatEngine(db)
    result = await chat_engine.process_message(
        conversation_id=conversation.id,
        message=request.message,
        document_id=request.document_id,
    )

    # Fetch the last assistant message id for the response payload.
    assistant_message = (
        db.query(Message)
        .filter(Message.conversation_id == conversation.id, Message.role == "assistant")
        .order_by(Message.created_at.desc())
        .first()
    )
    if not assistant_message:
        # Extremely defensive – should not happen, but keeps API stable.
        raise HTTPException(status_code=500, detail="Assistant message was not persisted")
    
    return ChatResponse(
        conversation_id=conversation.id,
        message_id=assistant_message.id,
        answer=result["answer"],
        sources=result.get("sources", []),
        processing_time=result.get("processing_time", 0.0)
    )


@router.get("/conversations")
async def list_conversations(
    skip: int = 0,
    limit: int = 10,
    db: Session = Depends(get_db)
):
    """
    Get list of all conversations
    """
    conversations = db.query(Conversation).order_by(
        Conversation.updated_at.desc()
    ).offset(skip).limit(limit).all()
    
    return {
        "conversations": [
            {
                "id": conv.id,
                "title": conv.title,
                "created_at": conv.created_at,
                "updated_at": conv.updated_at,
                "document_id": conv.document_id,
                "message_count": len(conv.messages)
            }
            for conv in conversations
        ],
        "total": db.query(Conversation).count()
    }


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: int,
    db: Session = Depends(get_db)
):
    """
    Get conversation details with all messages
    """
    conversation = db.query(Conversation).filter(
        Conversation.id == conversation_id
    ).first()
    
    if not conversation:
        raise HTTPException(status_code=404, detail="Conversation not found")
    
    return {
        "id": conversation.id,
        "title": conversation.title,
        "created_at": conversation.created_at,
        "document_id": conversation.document_id,
        "messages": [
            {
                "id": msg.id,
                "role": msg.role,
                "content": msg.content,
                "sources": msg.sources,
                "created_at": msg.created_at
            }
            for msg in conversation.messages
        ]
    }


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: int,
    db: Session = Depends(get_db)
):
    """
    Delete a conversation and all its messages
    """
    conversation = db.query(Conversation).filter(
        Conversation.id == conversation_id
    ).first()
    
    if not conversation:
        raise HTTPException(status_code=404, detail="Conversation not found")
    
    db.delete(conversation)
    db.commit()
    
    return {"message": "Conversation deleted successfully"}


@router.websocket("/ws/chat/{conversation_id}")
async def websocket_chat(websocket: WebSocket, conversation_id: int):
    """Real-time chat over WebSocket (bonus).

    Protocol
    --------
    Client sends JSON messages:
        { "message": "...", "document_id": 123 | null }

    Server replies with JSON:
        { "type": "assistant", "data": <same schema as POST /api/chat> }
      or
        { "type": "error", "detail": "..." }

    Notes
    -----
    - This endpoint reuses the same ChatEngine used by the HTTP API.
    - For simplicity we deliver one response per incoming message.
    """
    await websocket.accept()
    try:
        while True:
            payload = await websocket.receive_json()
            msg = (payload.get("message") or "").strip()
            if not msg:
                await websocket.send_json({"type": "error", "detail": "Empty message"})
                continue

            doc_id = payload.get("document_id", None)

            # Create a DB session per websocket message to keep lifespan clear.
            db = SessionLocal(bind=get_engine())
            try:
                engine = ChatEngine(db)
                result = await engine.process_message(
                    conversation_id=conversation_id,
                    message=msg,
                    document_id=doc_id,
                )

                # Load last assistant message id for symmetry with HTTP.
                assistant_message = (
                    db.query(Message)
                    .filter(Message.conversation_id == conversation_id, Message.role == "assistant")
                    .order_by(Message.created_at.desc())
                    .first()
                )

                await websocket.send_json(
                    {
                        "type": "assistant",
                        "data": {
                            "conversation_id": conversation_id,
                            "message_id": assistant_message.id if assistant_message else None,
                            "answer": result.get("answer"),
                            "sources": result.get("sources", []),
                            "processing_time": result.get("processing_time", 0.0),
                        },
                    }
                )
            finally:
                db.close()

    except WebSocketDisconnect:
        return
    except Exception as e:
        # If something goes wrong, attempt to notify the client (if possible).
        try:
            await websocket.send_json({"type": "error", "detail": str(e)})
        except Exception:
            pass
        return
