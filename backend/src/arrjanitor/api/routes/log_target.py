"""Sending log events elsewhere (SPEC 11.1)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from ..deps import Principal, require_auth
from ..errors import not_implemented
from ..schemas import LoggingOut, LoggingPatch, LogTestOut

router = APIRouter(prefix="/logging", tags=["logging"])
Auth = Annotated[Principal, Depends(require_auth)]


@router.get("", response_model=LoggingOut)
def get_logging(_: Auth) -> LoggingOut:
    raise not_implemented("sending log events")


@router.patch("", response_model=LoggingOut, summary="Takes effect at once")
def patch_logging(body: LoggingPatch, _: Auth) -> LoggingOut:
    raise not_implemented("sending log events")


@router.post("/test", response_model=LogTestOut, summary="Sends one test event with the given, unsaved values")
def test_logging(body: LoggingPatch, _: Auth) -> LogTestOut:
    raise not_implemented("sending log events")
