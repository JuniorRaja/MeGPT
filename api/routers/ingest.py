import secrets

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status

from config import settings

from limiter import limiter
from models.ingest import IngestRequest, IngestResponse
from services.knowledge_service import build_chunks, refresh_keyword_index, store_chunks
from services.qdrant_service import qdrant_service



def require_admin_key(x_admin_key: str = Header(default="")) -> None:
    """The API is public (the browser calls it), so writing to the knowledge
    base needs ADMIN_API_KEY. With no key configured, ingest is switched off."""
    if not settings.admin_api_key:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Ingest is disabled: set ADMIN_API_KEY on the API.")
    if not secrets.compare_digest(x_admin_key, settings.admin_api_key):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing or wrong X-Admin-Key header.")


router = APIRouter()


@router.post("", response_model=IngestResponse, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin_key)])
@limiter.limit("120/minute")
async def ingest(request: Request, req: IngestRequest) -> IngestResponse:
    chunks = build_chunks(req.text, req.source, req.category, req.title, req.questions)
    if not chunks:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Text produced no chunks after splitting.",
        )

    try:
        count = await store_chunks(chunks, replace_source=req.source if req.replace else None)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Storing chunks failed: {exc}",
        )

    # New text should be findable by keyword straight away, not after a restart.
    await refresh_keyword_index()

    return IngestResponse(chunks_created=count, source=req.source, category=req.category)


@router.get("/count")
async def vector_count() -> dict:
    count = await qdrant_service.count()
    return {"collection": qdrant_service.collection, "vectors": count}
