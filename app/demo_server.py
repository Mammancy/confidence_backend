"""Run an isolated, local-only Confidence demonstration without paid AI."""
import argparse
import asyncio
from datetime import datetime, timedelta, timezone
from getpass import getpass
import os
from pathlib import Path
import secrets


def seed_demo(db, password: str):
    from sqlalchemy import select
    from app.models import User
    from app.schemas.user import SignUpRequest
    from app.services.auth_service import AuthService
    from app.services.entitlement_service import EntitlementService
    from app.services.lesson_service import LessonService
    from app.routes.world_missions import assign_mission

    existing = db.scalar(select(User).where(User.email == "demo@confidence.example"))
    if existing:
        return
    user = AuthService(db).sign_up(SignUpRequest(
        full_name="Confidence Demo", email="demo@confidence.example",
        phone_number="0000000000", country="Nigeria", state="Lagos", password=password,
    ))
    user.learning_goal = "Speak confidently in job interviews"
    EntitlementService(db).grant_premium(user.id, datetime.now(timezone.utc) + timedelta(days=30))
    LessonService(db).complete_lesson("beginner-foundations", user_id=user.id)
    assign_mission("greeting", current_user=user, db=db)
    db.commit()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--lan", action="store_true", help="Allow access from devices on your trusted local network")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Choose a port between 1024 and 65535.")
    data = Path(__file__).resolve().parents[1] / ".demo-data"
    data.mkdir(exist_ok=True)
    database = data / "confidence-demo.sqlite"
    # Ignore project .env and explicitly isolate all service credentials.
    os.environ.update({
        "PYTHON_DOTENV_DISABLED": "1", "ENVIRONMENT": "development", "DEBUG": "false",
        "DATABASE_URL": "sqlite:///" + database.as_posix(),
        "JWT_SECRET_KEY": secrets.token_urlsafe(48), "AI_PROVIDER": "openai",
        "OPENAI_API_KEY": "", "OPENROUTER_API_KEY": "", "AI_API_KEY": "", "GROQ_API_KEY": "",
        "COLAB_RELAY_ENABLED": "false", "OPENAI_STARTUP_CLIENT_CHECK": "false",
        "SMTP_HOST": "", "SMTP_USERNAME": "", "SMTP_PASSWORD": "", "SMTP_FROM_EMAIL": "",
        "PLAY_PACKAGE_NAME": "", "PLAY_PREMIUM_PRODUCT_ID": "",
        "PRONUNCIATION_AUDIO_DIR": str(data / "audio"),
    })
    from app.database.session import SessionLocal, init_db
    from app.models import User
    from sqlalchemy import select

    asyncio.run(init_db())
    with SessionLocal() as db:
        exists = db.scalar(select(User.id).where(User.email == "demo@confidence.example"))
        if not exists:
            password = getpass("Choose a local demo password (at least 10 characters): ")
            if len(password) < 10 or password != getpass("Confirm demo password: "):
                raise SystemExit("Password was too short or did not match.")
            seed_demo(db, password)
    import uvicorn
    print("Local demo account: demo@confidence.example")
    print("AI uses the built-in coach. Demo data is stored separately in .demo-data.")
    if args.lan:
        print("LAN access enabled. Use only on a trusted private network.")
    uvicorn.run("app.main:app", host="0.0.0.0" if args.lan else "127.0.0.1",
                port=args.port, access_log=False)


if __name__ == "__main__":
    main()
