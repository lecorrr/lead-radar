"""HTTP API for n8n. Every route except /health needs the bearer token from
LEAD_RADAR_API_TOKEN; the comparison takes the same time whether or not it matches."""

from __future__ import annotations

import logging
import secrets
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from lead_radar import __version__
from lead_radar.config import ConfigError, Settings
from lead_radar.contracts import OsmTag, QualifyRequest, QualifyResponse
from lead_radar.service import Qualifier, UnknownProfileError
from lead_radar.wiring import open_qualifier

log = logging.getLogger(__name__)

MAX_BODY_BYTES = 512 * 1024
MIN_TOKEN_LENGTH = 32

QualifierFactory = Callable[[Settings], AbstractAsyncContextManager[Qualifier]]


class ProfileSummary(BaseModel):
    """What n8n needs to search the map for a profile."""

    name: str
    label: str
    osm: list[OsmTag]


class Health(BaseModel):
    status: str
    version: str
    model: str


_bearer = HTTPBearer(auto_error=False)


def _authorized(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    expected: str = request.app.state.api_token
    offered = credentials.credentials if credentials is not None else ""
    if not secrets.compare_digest(offered.encode(), expected.encode()):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "a valid bearer token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _qualifier(request: Request) -> Qualifier:
    qualifier: Qualifier = request.app.state.qualifier
    return qualifier


open_routes = APIRouter()
routes = APIRouter(prefix="/api/v1", dependencies=[Depends(_authorized)])


@open_routes.get("/health")
async def health(request: Request) -> Health:
    return Health(status="ok", version=__version__, model=_qualifier(request).model_name)


@routes.get("/profiles/{name}")
async def profile(name: str, request: Request) -> ProfileSummary:
    try:
        found = _qualifier(request).profile(name)
    except UnknownProfileError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from None
    return ProfileSummary(name=found.name, label=found.label, osm=list(found.osm))


@routes.post("/qualify")
async def qualify(body: QualifyRequest, request: Request) -> QualifyResponse:
    try:
        return await _qualifier(request).qualify(body)
    except UnknownProfileError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from None


async def _limit_and_trace(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    request_id = uuid.uuid4().hex[:12]
    length = request.headers.get("content-length")
    if length is None and request.method in {"POST", "PUT", "PATCH"}:
        return JSONResponse({"detail": "Content-Length is required"}, status_code=411)
    if length is not None and (not length.isdigit() or int(length) > MAX_BODY_BYTES):
        return JSONResponse({"detail": "request body too large"}, status_code=413)
    try:
        response = await call_next(request)
    except Exception:  # the process boundary: log it, answer 500 without internals
        log.exception("request failed request_id=%s path=%s", request_id, request.url.path)
        response = JSONResponse(
            {"detail": "internal error", "request_id": request_id}, status_code=500
        )
    response.headers["X-Request-Id"] = request_id
    return response


def create_app(settings: Settings, factory: QualifierFactory = open_qualifier) -> FastAPI:
    token = settings.api_token.get_secret_value() if settings.api_token else ""
    if len(token) < MIN_TOKEN_LENGTH:
        raise ConfigError(
            f"LEAD_RADAR_API_TOKEN must be at least {MIN_TOKEN_LENGTH} characters "
            "(run `lead-radar make-env`)"
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with factory(settings) as qualifier:
            app.state.qualifier = qualifier
            yield

    app = FastAPI(title="lead-radar", version=__version__, lifespan=lifespan, docs_url=None)
    app.state.api_token = token
    app.include_router(open_routes)
    app.include_router(routes)
    app.middleware("http")(_limit_and_trace)
    return app
