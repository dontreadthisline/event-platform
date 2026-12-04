"""接口层：众验路由。"""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ...application.submit_verdict import SubmitVerdictCommand
from ...domain.verdict import VerdictKind
from ..deps import Container
from .events import get_container

router = APIRouter(prefix="/v1")


class VerdictRequest(BaseModel):
    uid: int = Field(gt=0)
    verdict: Literal["CONFIRM", "DENY"]
    lng: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-90, le=90)


class VerdictResponse(BaseModel):
    event_id: int
    status: str
    score: float
    expire_at: datetime
    duplicate: bool


@router.post("/events/{event_id}/verdicts")
async def submit_verdict(
    event_id: int, body: VerdictRequest, c: Container = Depends(get_container)
) -> VerdictResponse:
    result = await c.submit_verdict.execute(
        SubmitVerdictCommand(
            event_id=event_id,
            uid=body.uid,
            kind=VerdictKind(body.verdict),
            lng=body.lng,
            lat=body.lat,
        )
    )
    return VerdictResponse(
        event_id=result.event_id,
        status=result.status.value,
        score=round(result.score, 3),
        expire_at=result.expire_at,
        duplicate=result.duplicate,
    )
