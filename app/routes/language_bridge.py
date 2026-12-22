"""Hausa phrase guidance without sending text to an external provider."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.dependencies.auth import get_current_user
from app.models.user import User
from app.services.hausa_learning_service import HausaLearningService
from app.services.rate_limit_service import user_limit

router = APIRouter(prefix="/language-bridge", tags=["language-bridge"])


class BridgeRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


@router.post("/hausa", dependencies=[Depends(user_limit("language-bridge", 60, 60))])
def hausa_bridge(payload: BridgeRequest, current_user: User = Depends(get_current_user)) -> dict:
    result = HausaLearningService().process(payload.text)
    return {
        "supported": result.is_hausa,
        "english_suggestion": result.english_text if result.is_hausa else "",
        "explanation": result.explanation if result.is_hausa else "No supported Hausa phrase was recognized.",
        "detected_terms": result.detected_terms,
        "method": "local_phrase_rules",
    }
