"""Private pronunciation recording storage and ownership checks."""
from pathlib import Path
import os
import re

APP_DIR = Path(__file__).resolve().parents[1]
LEGACY_DIR = APP_DIR / "static" / "uploads" / "pronunciation"
PRIVATE_DIR = Path(os.getenv("PRONUNCIATION_AUDIO_DIR") or APP_DIR.parent / "private_uploads" / "pronunciation")
_NAME = re.compile(r"user-([1-9][0-9]*)-[a-z0-9_-]{1,48}-[0-9a-f]{32}\.(webm|m4a|mp3|wav|ogg)")

def owned_audio_path(filename: str, user_id: int) -> Path | None:
    match = _NAME.fullmatch(filename)
    if not match or int(match.group(1)) != user_id:
        return None
    for directory in (PRIVATE_DIR, LEGACY_DIR):
        candidate = directory / filename
        if candidate.is_file() and candidate.resolve().parent == directory.resolve():
            return candidate
    return None

def filename_from_owned_url(url: str, user_id: int) -> str | None:
    if not url:
        return None
    filename = url.rsplit("/", 1)[-1]
    from app.config.settings import get_settings
    prefix = get_settings().api_v1_prefix + "/pronunciation/audio/"
    if url not in (prefix + filename, "/static/uploads/pronunciation/" + filename):
        return None
    return filename if owned_audio_path(filename, user_id) else None

def private_audio_url(filename: str) -> str:
    from app.config.settings import get_settings
    return get_settings().api_v1_prefix + "/pronunciation/audio/" + filename
