# Confidence Colab Render demo

This branch runs a synthetic-only FastAPI test service. It is intended for a single free Render web service and one Colab worker. It does not expose the normal learner API or store learner data. The relay queue is in memory and resets on restart.

Deploy `render.yaml` as a Render Blueprint, or use `pip install -r requirements.txt` and `uvicorn demo_main:app --host 0.0.0.0 --port $PORT --workers 1` in a free Python web service. Set `ENVIRONMENT=development`, `COLAB_RELAY_ENABLED=true`, `OPENAI_TIMEOUT_SECONDS=90` and `OPENAI_MAX_RETRIES=0`. Set `COLAB_RELAY_TOKEN` to a private random value of at least 32 characters. Never commit the token.

In the Colab notebook, set the private secrets `CONFIDENCE_BACKEND_URL` to the Render HTTPS URL ending in `/api/v1` and `CONFIDENCE_RELAY_TOKEN` to the same token. Enable `RUN_BACKEND_WORKER` and run the worker cell on a GPU runtime. Keep the notebook running during the test.

Check `/api/v1/health`. With the relay token as a bearer credential, POST to `/api/v1/colab-demo/chat/greeting`, `/grammar`, or `/conversation` under the same chat path. The response should show `Qwen/Qwen3-4B-Instruct-2507` and `fallback_used: false`. The free service may sleep and take time to wake. Do not use this prototype for real learner conversations.
