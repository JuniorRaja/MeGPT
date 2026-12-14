import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from config import settings
from limiter import limiter
from routers import audio, chat, feedback, health, ingest, sessions
from services.embed_service import embed_service
from services.knowledge_service import refresh_keyword_index
from services.pocketbase_service import pocketbase_service
from services.qdrant_service import qdrant_service
from services.tracing_service import tracing_service


@asynccontextmanager
async def lifespan(app: FastAPI):
    await qdrant_service.ensure_collection()
    # Keyword search covers everything stored in Qdrant, not only persona.json.
    await refresh_keyword_index()
    # Load the embedding model now rather than on the first visitor's question.
    warm_task = asyncio.create_task(embed_service.warm_up())
    # PocketBase may still be booting; create/patch collections in the background.
    schema_task = asyncio.create_task(pocketbase_service.ensure_schema_with_retry())
    yield
    schema_task.cancel()
    warm_task.cancel()
    await tracing_service.flush()


app = FastAPI(
    title="MeGPT API",
    description="Digital twin of Prasanna R",
    version="1.0.0",
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router, tags=["health"])
app.include_router(chat.router, prefix="/chat", tags=["chat"])
app.include_router(audio.router, prefix="/audio", tags=["audio"])
app.include_router(ingest.router, prefix="/ingest", tags=["ingest"])
app.include_router(sessions.router, prefix="/sessions", tags=["sessions"])
app.include_router(feedback.router, prefix="/feedback", tags=["feedback"])
