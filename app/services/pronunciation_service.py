from __future__ import annotations

import base64
import binascii
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.pronunciation import (
    PronunciationExercise,
    PronunciationPracticeAttempt,
    PronunciationPracticeSession,
)
from app.services import audio_storage
from app.schemas.pronunciation import (
    PronunciationAudioUploadCreate,
    PronunciationAudioUploadResponse,
    PronunciationAttemptCreate,
    PronunciationAttemptResponse,
    PronunciationAttemptUpdate,
    PronunciationExerciseResponse,
    PronunciationProgressResponse,
    PronunciationSessionCreate,
    PronunciationSessionResponse,
)

MAX_AUDIO_UPLOAD_BYTES = 10 * 1024 * 1024
ALLOWED_AUDIO_TYPES = {
    "audio/webm": ".webm",
    "audio/mp4": ".m4a",
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/ogg": ".ogg",
}


DEFAULT_EXERCISES = [
    {
        "word": "thought",
        "phonetic_spelling": "thawt",
        "difficulty": "beginner",
        "example_sentences": ["I thought about your question.", "That was a thoughtful answer."],
        "pronunciation_tips": ["Place your tongue lightly between your teeth for th.", "Keep the vowel long and open."],
    },
    {
        "word": "world",
        "phonetic_spelling": "wurld",
        "difficulty": "beginner",
        "example_sentences": ["English is spoken around the world.", "She wants to travel the world."],
        "pronunciation_tips": ["Start with a rounded w sound.", "Hold the r before closing into ld."],
    },
    {
        "word": "comfortable",
        "phonetic_spelling": "kuhmf-ter-buhl",
        "difficulty": "intermediate",
        "example_sentences": ["This chair is comfortable.", "I feel comfortable speaking English."],
        "pronunciation_tips": ["Use three clear beats: kuhmf-ter-buhl.", "Do not over-pronounce the middle vowel."],
    },
    {
        "word": "schedule",
        "phonetic_spelling": "skeh-jool",
        "difficulty": "intermediate",
        "example_sentences": ["What is your schedule today?", "We need to schedule a meeting."],
        "pronunciation_tips": ["Use sk at the beginning for American English.", "Keep the final syllable smooth: jool."],
    },
    {
        "word": "entrepreneur",
        "phonetic_spelling": "ahn-truh-pruh-nur",
        "difficulty": "advanced",
        "example_sentences": ["She is a successful entrepreneur.", "An entrepreneur solves real problems."],
        "pronunciation_tips": ["Break it into four beats before speaking quickly.", "Keep the final r controlled and short."],
    },
]


class PronunciationService:
    def __init__(self, db: Session):
        self.db = db

    def seed_default_exercises(self) -> None:
        existing_words = {
            row[0]
            for row in self.db.query(PronunciationExercise.word).filter(
                PronunciationExercise.word.in_([item["word"] for item in DEFAULT_EXERCISES])
            )
        }
        for item in DEFAULT_EXERCISES:
            if item["word"] in existing_words:
                continue
            self.db.add(PronunciationExercise(**item))
        self.db.commit()

    def list_exercises(self, difficulty: str | None = None, limit: int = 20) -> list[PronunciationExerciseResponse]:
        query = self.db.query(PronunciationExercise).order_by(PronunciationExercise.difficulty, PronunciationExercise.word)
        if difficulty:
            query = query.filter(PronunciationExercise.difficulty == difficulty)
        return [PronunciationExerciseResponse.model_validate(row) for row in query.limit(limit).all()]

    def create_session(self, payload: PronunciationSessionCreate) -> PronunciationSessionResponse:
        exercises = self._resolve_exercises(payload)
        if not exercises:
            raise ValueError("No pronunciation words found for this request.")
        practice_session = PronunciationPracticeSession(
            client_session_id=payload.session_id,
            user_id=payload.user_id,
            target_word_count=len(exercises),
        )
        self.db.add(practice_session)
        self.db.commit()
        self.db.refresh(practice_session)
        return self._session_response(practice_session, exercises)

    def record_attempt(
        self,
        practice_session_id: int,
        payload: PronunciationAttemptCreate,
        user_id: int | None = None,
    ) -> PronunciationAttemptResponse:
        practice_session = self.db.get(PronunciationPracticeSession, practice_session_id)
        if practice_session is None:
            raise ValueError("Pronunciation practice session not found.")
        if user_id is not None and practice_session.user_id != user_id:
            raise PermissionError("Not authorized for this pronunciation session.")

        exercise = self.db.get(PronunciationExercise, payload.exercise_id)
        if exercise is None:
            raise ValueError("Pronunciation exercise not found.")

        audio_url = None
        if payload.recorded_audio_url:
            filename = audio_storage.filename_from_owned_url(payload.recorded_audio_url, user_id or practice_session.user_id or 0)
            if not filename:
                raise PermissionError("Recording does not belong to this user.")
            audio_url = audio_storage.private_audio_url(filename)
        attempt = PronunciationPracticeAttempt(
            practice_session_id=practice_session.id,
            exercise_id=exercise.id,
            user_id=practice_session.user_id,
            recorded_audio_url=audio_url,
            display_name=payload.display_name,
            is_favorite=payload.is_favorite,
            duration_ms=payload.duration_ms,
            notes=payload.notes,
            scoring_status="not_scored",
            score=None,
            feedback=f"Practice of {exercise.word} was recorded. No acoustic assessment was performed.",
        )
        self.db.add(attempt)

        practice_session.current_word_index = min(
            practice_session.current_word_index + 1,
            max(practice_session.target_word_count, 1),
        )
        if practice_session.current_word_index >= practice_session.target_word_count:
            practice_session.status = "completed"
            practice_session.completed_at = datetime.now(timezone.utc)

        self.db.commit()
        self.db.refresh(attempt)

        return PronunciationAttemptResponse(
            attempt_id=attempt.id,
            practice_session_id=attempt.practice_session_id,
            exercise_id=attempt.exercise_id,
            recorded_audio_url=attempt.recorded_audio_url,
            display_name=attempt.display_name,
            is_favorite=attempt.is_favorite,
            scoring_status=attempt.scoring_status,
            score=attempt.score,
            feedback=attempt.feedback,
            progress=self.get_progress(practice_session.client_session_id, practice_session.user_id),
            created_at=attempt.created_at,
        )

    @staticmethod
    def _score_attempt(duration_ms: int | None, has_audio: bool, difficulty: str) -> int:
        duration_seconds = (duration_ms or 0) / 1000
        score = 55
        if has_audio:
            score += 10
        if duration_seconds >= 3:
            score += 8
        if duration_seconds >= 8:
            score += 10
        if duration_seconds >= 15:
            score += 7
        if difficulty == "intermediate":
            score += 3
        elif difficulty == "advanced":
            score += 5
        return max(40, min(score, 95))

    @staticmethod
    def _feedback_for_score(score: int, word: str) -> str:
        if score >= 85:
            return f"Strong speaking practice. Your recording for {word} shows clear pacing and steady pronunciation."
        if score >= 70:
            return f"Good practice. Try repeating {word} once more with slightly clearer stress and a slower finish."
        return f"Your attempt was saved. Practice {word} again with a longer recording and clearer final sounds."

    def update_attempt(
        self,
        attempt_id: int,
        payload: PronunciationAttemptUpdate,
        *,
        user_id: int,
    ) -> PronunciationAttemptResponse:
        attempt = self.db.get(PronunciationPracticeAttempt, attempt_id)
        if attempt is None:
            raise ValueError("Pronunciation attempt not found.")
        if attempt.user_id != user_id:
            raise PermissionError("Not authorized for this pronunciation attempt.")

        if payload.display_name is not None:
            attempt.display_name = payload.display_name.strip()
        if payload.is_favorite is not None:
            attempt.is_favorite = payload.is_favorite
        self.db.add(attempt)
        self.db.commit()
        self.db.refresh(attempt)

        practice_session = self.db.get(PronunciationPracticeSession, attempt.practice_session_id)
        session_id = practice_session.client_session_id if practice_session else ""

        return PronunciationAttemptResponse(
            attempt_id=attempt.id,
            practice_session_id=attempt.practice_session_id,
            exercise_id=attempt.exercise_id,
            recorded_audio_url=attempt.recorded_audio_url,
            display_name=attempt.display_name,
            is_favorite=attempt.is_favorite,
            scoring_status=attempt.scoring_status,
            score=attempt.score,
            feedback=attempt.feedback,
            progress=self.get_progress(session_id, attempt.user_id),
            created_at=attempt.created_at,
        )

    def delete_attempt(self, attempt_id: int, *, user_id: int) -> None:
        attempt = self.db.get(PronunciationPracticeAttempt, attempt_id)
        if attempt is None:
            raise ValueError("Pronunciation attempt not found.")
        if attempt.user_id != user_id:
            raise PermissionError("Not authorized for this pronunciation attempt.")

        audio_url = attempt.recorded_audio_url
        self.db.delete(attempt)
        self.db.commit()
        self._delete_local_audio(audio_url, user_id)

    def save_audio_upload(
        self,
        payload: PronunciationAudioUploadCreate,
        *,
        user_id: int,
    ) -> PronunciationAudioUploadResponse:
        from app.config.settings import get_settings
        if not audio_storage.upload_storage_ready(get_settings().environment):
            raise HTTPException(status_code=503, detail="Private audio storage is unavailable.")
        content_type = payload.content_type.split(";")[0].strip().lower()
        extension = ALLOWED_AUDIO_TYPES.get(content_type)
        if extension is None:
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail="Unsupported audio format.",
            )

        if len(payload.data_base64) > ((MAX_AUDIO_UPLOAD_BYTES + 2) // 3) * 4 + 256:
            raise HTTPException(status_code=413, detail="Audio recording is too large.")
        try:
            audio_bytes = base64.b64decode(self._strip_data_url(payload.data_base64), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid audio payload.",
            ) from exc

        if not audio_bytes:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Audio payload is empty.",
            )
        if len(audio_bytes) > MAX_AUDIO_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Audio recording is too large.",
            )

        upload_dir = audio_storage.PRIVATE_DIR
        upload_dir.mkdir(parents=True, exist_ok=True)
        safe_stem = self._safe_filename_stem(payload.filename) or "recording"
        filename = f"user-{user_id}-{safe_stem}-{uuid4().hex}{extension}"
        file_path = upload_dir / filename
        file_path.write_bytes(audio_bytes)

        return PronunciationAudioUploadResponse(
            audio_url=audio_storage.private_audio_url(filename),
            content_type=content_type,
            size_bytes=len(audio_bytes),
            duration_ms=payload.duration_ms,
        )

    def get_progress(self, session_id: str, user_id: int | None = None) -> PronunciationProgressResponse:
        session_query = self.db.query(PronunciationPracticeSession).filter(
            PronunciationPracticeSession.client_session_id == session_id
        )
        if user_id is not None:
            session_query = session_query.filter(PronunciationPracticeSession.user_id == user_id)
        sessions = session_query.order_by(PronunciationPracticeSession.created_at.desc()).all()
        session_ids = [row.id for row in sessions]

        attempts_count = 0
        scored_attempts_count = 0
        words_practiced = 0
        last_practiced_at = None
        if session_ids:
            attempts_count = self.db.query(PronunciationPracticeAttempt).filter(
                PronunciationPracticeAttempt.practice_session_id.in_(session_ids)
            ).count()
            scored_attempts_count = self.db.query(PronunciationPracticeAttempt).filter(
                PronunciationPracticeAttempt.practice_session_id.in_(session_ids),
                PronunciationPracticeAttempt.scoring_status == "scored",
                PronunciationPracticeAttempt.score.is_not(None),
            ).count()
            words_practiced = self.db.query(PronunciationPracticeAttempt.exercise_id).filter(
                PronunciationPracticeAttempt.practice_session_id.in_(session_ids)
            ).distinct().count()
            last_practiced_at = self.db.query(func.max(PronunciationPracticeAttempt.created_at)).filter(
                PronunciationPracticeAttempt.practice_session_id.in_(session_ids)
            ).scalar()

        active_session = sessions[0] if sessions else None
        completed_sessions = sum(1 for row in sessions if row.status == "completed")
        scoring_status = "unavailable"
        if attempts_count > 0:
            scoring_status = ("scored" if scored_attempts_count == attempts_count else
                              "partial" if scored_attempts_count else "not_scored")
        return PronunciationProgressResponse(
            session_id=session_id,
            user_id=user_id,
            active_session_id=active_session.id if active_session else None,
            active_status=active_session.status if active_session else None,
            words_practiced=words_practiced,
            attempts_count=attempts_count,
            completed_sessions=completed_sessions,
            last_practiced_at=last_practiced_at,
            scoring_ready=False,
            scoring_status=scoring_status,
        )

    def _resolve_exercises(self, payload: PronunciationSessionCreate) -> list[PronunciationExercise]:
        query = self.db.query(PronunciationExercise)
        if payload.exercise_ids:
            query = query.filter(PronunciationExercise.id.in_(payload.exercise_ids))
        elif payload.difficulty:
            query = query.filter(PronunciationExercise.difficulty == payload.difficulty)
        return query.order_by(PronunciationExercise.id).limit(payload.limit).all()

    @staticmethod
    def _strip_data_url(value: str) -> str:
        if "," in value and value.lstrip().startswith("data:"):
            return value.split(",", 1)[1]
        return value

    @staticmethod
    def _safe_filename_stem(filename: str | None) -> str:
        if not filename:
            return ""
        stem = Path(filename).stem.lower()
        return re.sub(r"[^a-z0-9_-]+", "-", stem).strip("-")[:48]

    @staticmethod
    def _delete_local_audio(audio_url: str | None, user_id: int) -> None:
        filename = audio_storage.filename_from_owned_url(audio_url or "", user_id)
        file_path = audio_storage.owned_audio_path(filename, user_id) if filename else None
        if file_path is not None:
            file_path.unlink(missing_ok=True)

    def _session_response(
        self,
        practice_session: PronunciationPracticeSession,
        exercises: list[PronunciationExercise],
    ) -> PronunciationSessionResponse:
        return PronunciationSessionResponse(
            practice_session_id=practice_session.id,
            session_id=practice_session.client_session_id,
            user_id=practice_session.user_id,
            status=practice_session.status,
            current_word_index=practice_session.current_word_index,
            target_word_count=practice_session.target_word_count,
            exercises=[PronunciationExerciseResponse.model_validate(row) for row in exercises],
            created_at=practice_session.created_at,
        )
