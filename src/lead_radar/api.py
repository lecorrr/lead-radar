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
from lead_radar.contracts import (
    FirmsRequest,
    FirmsResponse,
    LearnReport,
    LearnRequest,
    OsmTag,
    QualifyRequest,
    QualifyResponse,
)
from lead_radar.learning import Learner
from lead_radar.osm import AreaError
from lead_radar.osm_extract import FirmFinder, MapError
from lead_radar.service import Qualifier, UnknownProfileError
from lead_radar.wiring import open_firm_finder, open_learner, open_qualifier

log = logging.getLogger(__name__)

MAX_BODY_BYTES = 512 * 1024
MIN_TOKEN_LENGTH = 32

QualifierFactory = Callable[[Settings], AbstractAsyncContextManager[Qualifier]]
FinderFactory = Callable[[Settings], AbstractAsyncContextManager[FirmFinder]]
LearnerFactory = Callable[[Settings], AbstractAsyncContextManager[Learner]]


class ProfileSummary(BaseModel):
    """A profile's name and label, and the map tags its firms carry."""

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


def _finder(request: Request) -> FirmFinder:
    finder: FirmFinder = request.app.state.finder
    return finder


def _learner(request: Request) -> Learner:
    learner: Learner = request.app.state.learner
    return learner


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


@routes.post("/firms")
async def find_firms(body: FirmsRequest, request: Request) -> FirmsResponse:
    """The firms of a profile in an area, from the map file. The first search downloads the
    file (about 890 MB for Ukraine) and can take half an hour; later ones reuse it."""
    try:
        found = _qualifier(request).profile(body.profile)
        return await _finder(request).find(found, body.area_relation_id, body.area_label)
    except UnknownProfileError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from None
    except AreaError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from None
    except MapError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from None


@routes.post("/qualify")
async def qualify(body: QualifyRequest, request: Request) -> QualifyResponse:
    try:
        return await _qualifier(request).qualify(body)
    except UnknownProfileError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from None


@routes.post("/learn")
async def learn(body: LearnRequest, request: Request) -> LearnReport:
    """Learn from a run after it ended: store the outcomes from Airtable, have the reviewer
    judge the unsure firms again, and test a lesson set drawn from the mistakes. Minutes with a
    reviewer that reasons at length."""
    try:
        return await _learner(request).learn(body)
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


def create_app(
    settings: Settings,
    factory: QualifierFactory = open_qualifier,
    finder_factory: FinderFactory = open_firm_finder,
    learner_factory: LearnerFactory = open_learner,
) -> FastAPI:
    token = settings.api_token.get_secret_value() if settings.api_token else ""
    if len(token) < MIN_TOKEN_LENGTH:
        raise ConfigError(
            f"LEAD_RADAR_API_TOKEN must be at least {MIN_TOKEN_LENGTH} characters "
            "(run `lead-radar make-env`)"
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with (
            factory(settings) as qualifier,
            finder_factory(settings) as finder,
            learner_factory(settings) as learner,
        ):
            app.state.qualifier = qualifier
            app.state.finder = finder
            app.state.learner = learner
            yield

    app = FastAPI(title="lead-radar", version=__version__, lifespan=lifespan, docs_url=None)
    app.state.api_token = token
    app.include_router(open_routes)
    app.include_router(routes)
    app.middleware("http")(_limit_and_trace)
    return app
