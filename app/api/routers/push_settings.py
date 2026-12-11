"""Web Push settings for the panel: status and one test notification."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlmodel import Session

from app.api.deps import enforce_route_permission, get_session
from app.schemas import TestResult
from app.services.push import active_subscriptions, get_runtime_push, send_test_push

router = APIRouter(
    prefix="/api/settings/push",
    tags=["settings"],
    dependencies=[Depends(enforce_route_permission)],
)


class PushRead(BaseModel):
    configured: bool
    subscriptions: int
    public_key: str


@router.get("", response_model=PushRead)
def read_push(session: Session = Depends(get_session)) -> PushRead:
    """Say whether Web Push is configured and how many phones are active."""
    config = get_runtime_push()
    return PushRead(
        configured=config is not None,
        subscriptions=len(active_subscriptions(session)),
        public_key=config.public_key if config else "",
    )


@router.post("/test", response_model=TestResult)
def test_push(session: Session = Depends(get_session)) -> TestResult:
    """Send one test notification to every active phone."""
    ok, message = send_test_push(session)
    return TestResult(ok=ok, message=message)


__all__ = ["router"]
