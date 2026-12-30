"""Prowlarr and the pairing of trackers with its indexers (SPEC 5.9)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from ..deps import Principal, require_auth
from ..errors import not_implemented
from ..schemas import IndexerOut, PairIn, PairOut, PairTestOut, ProwlarrIn, ProwlarrOut, TestResultOut

router = APIRouter(prefix="/prowlarr", tags=["prowlarr"])
Auth = Annotated[Principal, Depends(require_auth)]


@router.get("", response_model=ProwlarrOut | None, summary="null when it is not set up")
def get_prowlarr(_: Auth) -> ProwlarrOut | None:
    return None


@router.put("", response_model=ProwlarrOut)
def put_prowlarr(body: ProwlarrIn, _: Auth) -> ProwlarrOut:
    raise not_implemented("Prowlarr")


@router.delete("", status_code=204, summary="Also forgets the pairs and every search")
def delete_prowlarr(_: Auth) -> None:
    raise not_implemented("Prowlarr")


@router.post("/test", response_model=TestResultOut, summary="Test unsaved settings; api_key MASK uses the stored key")
def test_prowlarr(body: ProwlarrIn, _: Auth) -> TestResultOut:
    raise not_implemented("Prowlarr")


@router.get("/indexers", response_model=list[IndexerOut], summary="Asks Prowlarr now; 409 when it does not answer")
def list_indexers(_: Auth) -> list[IndexerOut]:
    raise not_implemented("Prowlarr")


@router.get("/pairs", response_model=list[PairOut], summary="One entry per tracker of the current torrents")
def list_pairs(_: Auth) -> list[PairOut]:
    raise not_implemented("Prowlarr")


@router.put("/pairs/{tracker_host}", response_model=PairOut)
def put_pair(tracker_host: str, body: PairIn, _: Auth) -> PairOut:
    raise not_implemented("Prowlarr")


@router.post("/pairs/{tracker_host}/test", response_model=PairTestOut)
def test_pair(tracker_host: str, body: PairIn, _: Auth) -> PairTestOut:
    """Looks for a working torrent of this tracker on the indexer. Found by its hash: the pair becomes "proven"."""
    raise not_implemented("Prowlarr")
