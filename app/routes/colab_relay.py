"""Authenticated worker endpoints. Disabled by default; development only."""
from typing import Literal

from fastapi import APIRouter, Header
from pydantic import BaseModel, Field

from app.services.colab_relay import authorize_worker, relay

router = APIRouter(prefix="/colab-relay", tags=["colab-relay"])


class CoachResult(BaseModel):
    correction: str = Field(max_length=2000)
    explanation: str = Field(max_length=2000)
    reply: str = Field(min_length=1, max_length=2000)
    suggested_topic: str = Field(max_length=2000)
    vocabulary: str = Field(max_length=2000)
    confidence_tip: str = Field(max_length=2000)


class WorkerResult(BaseModel):
    job_id: str = Field(min_length=36, max_length=36)
    result: CoachResult | None = None


@router.get("/jobs/next")
async def next_job(authorization: str | None = Header(default=None)):
    authorize_worker(authorization)
    return {"job": await relay.next_job()}


@router.post("/jobs/result")
async def submit_result(payload: WorkerResult, authorization: str | None = Header(default=None)):
    authorize_worker(authorization)
    accepted = relay.complete(payload.job_id, payload.result.model_dump() if payload.result else None)
    return {"accepted": accepted}
