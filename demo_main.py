"""Restricted synthetic-only Render entry point for the Colab prototype."""
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from app.ai.english_learning_pipeline import EnglishLearningPipeline
from app.ai.openai_service import OpenAIService
from app.ai.personality import CHAZY_SYSTEM_PROMPT
from app.config.settings import get_settings
from app.routes.colab_relay import router as relay_router
from app.services.colab_relay import authorize_worker, validate_relay_configuration

SAMPLES = {
    "greeting": "Hey, how is your day going?",
    "grammar": "Yesterday I goed to the market.",
    "conversation": "I have a presentation tomorrow and I feel nervous.",
}
busy = asyncio.Lock()


@asynccontextmanager
async def lifespan(_: FastAPI):
    if not get_settings().colab_relay_enabled:
        raise RuntimeError("The synthetic demo requires the Colab relay.")
    validate_relay_configuration()
    yield


app = FastAPI(title="Confidence Colab demo", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(relay_router, prefix="/api/v1")


@app.get("/api/v1/health")
async def health():
    return {"status": "ok", "mode": "synthetic-only"}


@app.post("/api/v1/colab-demo/chat/{sample}")
async def synthetic_chat(sample: str, authorization: str | None = Header(default=None)):
    authorize_worker(authorization)
    if sample not in SAMPLES:
        raise HTTPException(status_code=404, detail="Unknown synthetic sample.")
    if busy.locked():
        raise HTTPException(status_code=429, detail="Demo is busy.")
    async with busy:
        analysis = EnglishLearningPipeline().analyze(SAMPLES[sample])
        result = await OpenAIService().generate_learning_response(
            system_prompt=CHAZY_SYSTEM_PROMPT,
            grammar_analysis=analysis,
            coaching_context={"response_length_preference": "SHORT", "conversation_style": "natural_conversation"},
        )
    return {"model": result.model, "fallback_used": result.fallback_used,
            "learning_response": result.learning_response}
