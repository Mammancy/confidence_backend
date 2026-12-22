# Full backend staging on Render

Run `uvicorn staging_main:app --host 0.0.0.0 --port $PORT --workers 1` on the free web service. Set `ENVIRONMENT=development`, `COLAB_RELAY_ENABLED=true`, `OPENAI_TIMEOUT_SECONDS=90`, and `OPENAI_MAX_RETRIES=0`. Keep the existing private `COLAB_RELAY_TOKEN` and set a distinct random `STAGING_ACCESS_KEY` of at least 32 characters in Render's environment settings.

The full FastAPI application is available to trusted testers with the `X-Confidence-Staging-Key` header. Normal user authentication still applies to protected routes. The health endpoint, authenticated Colab relay, and fixed synthetic smoke-test endpoints remain accessible to the notebook. Keep the staging key out of source code and Android releases.

This is synthetic-only staging. SQLite, generated JWT keys, and the relay queue are ephemeral on free Render. Use one process. For production, provision durable PostgreSQL, set a persistent strong JWT secret, apply migrations, configure security and email settings, and use an inference host suitable for real learner data. Colab relay is development-only.
