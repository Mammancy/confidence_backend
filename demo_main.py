"""Render entry point. Activate full staging after the access key is configured."""
import os

if os.getenv("STAGING_ACCESS_KEY", "").strip():
    from staging_main import app
else:
    from synthetic_demo import app
