"""
Phase 4-5 API: serves meeting/entity data to the front end and exposes the
RAG "ask a question" endpoint.
"""
import os
from contextlib import asynccontextmanager

import anyio
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.routers import (
    meetings, entities, ask, auth, development, districts, election, jurisdiction, members, search,
    status, subscriptions,
)
from councilhound.config import JURISDICTION


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Load the embedding model before serving traffic — torch import +
    # model load costs ~20s on shared CPU, which must never land on a
    # user's first /ask (it stampedes with health checks and looks hung).
    from councilhound.embeddings.embed import embed_query

    await anyio.to_thread.run_sync(embed_query, "warmup")
    yield


app = FastAPI(title=f"CouncilHound API — {JURISDICTION.identity.short_name}", lifespan=lifespan)

# Comma-separated origins; "*" only for local dev. The Ask and account pages
# call the API from the browser with the sign-in cookie, so credentials are
# allowed; with "*" (dev) any origin is echoed back, since a credentialed
# response can't use a literal "*".
_origins = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=[] if "*" in _origins else _origins,
    allow_origin_regex=".*" if "*" in _origins else None,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "X-Turnstile-Token", "X-Ask-Test-Token"],
)

app.include_router(meetings.router, prefix="/meetings", tags=["meetings"])
app.include_router(entities.router, prefix="/entities", tags=["entities"])
app.include_router(development.router, prefix="/development", tags=["development"])
app.include_router(ask.router, prefix="/ask", tags=["ask"])
app.include_router(auth.router, prefix="/auth", tags=["auth"])
app.include_router(members.router, prefix="/members", tags=["members"])
if JURISDICTION.features.election:
    app.include_router(election.router, prefix="/election", tags=["election"])
if JURISDICTION.districts:
    app.include_router(districts.router, prefix="/districts", tags=["districts"])
app.include_router(search.router, prefix="/search", tags=["search"])
app.include_router(subscriptions.router, prefix="/subscriptions", tags=["subscriptions"])
app.include_router(status.router, prefix="/status", tags=["status"])
app.include_router(jurisdiction.router, prefix="/jurisdiction", tags=["jurisdiction"])


@app.get("/health")
def health():
    return {"status": "ok"}
