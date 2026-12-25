"""Check a hosted API without calling an AI provider or sending email."""
import argparse
import os
from urllib.parse import urlsplit

import httpx


def validate_base_url(value: str, allow_local_http=False) -> str:
    parsed = urlsplit(value)
    local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path.rstrip("/") != "/api/v1"
            or not (parsed.scheme == "https" or (allow_local_http and local and parsed.scheme == "http"))):
        raise ValueError("Use an HTTPS API base URL ending in /api/v1.")
    return value.rstrip("/")


def run_checks(client, *, email=None, password=None):
    checks = []

    def check(method, path, expected, **kwargs):
        response = client.request(method, path, **kwargs)
        if response.status_code != 200:
            raise RuntimeError(f"{method} {path} returned HTTP {response.status_code}.")
        try:
            value = response.json()
        except ValueError:
            raise RuntimeError(f"{method} {path} did not return JSON.") from None
        if not expected(value):
            raise RuntimeError(f"{method} {path} returned an unexpected response.")
        checks.append(method + " " + path)
        return value

    check("GET", "/health", lambda v: isinstance(v, dict) and v.get("status") == "ok")
    check("GET", "/health/ready", lambda v: isinstance(v, dict) and v.get("status") == "ready")
    if email is None and password is None:
        return checks
    if not email or not password:
        raise ValueError("Both smoke-test credentials are required.")
    login = check("POST", "/auth/signin", lambda v: isinstance(v, dict) and bool(v.get("access_token")),
                  json={"email": email, "password": password})
    headers = {"Authorization": "Bearer " + login["access_token"]}
    try:
        for path in ("/access/me", "/world-missions/", "/tomorrow-simulator/events", "/privacy/settings"):
            check("GET", path, lambda v: isinstance(v, dict), headers=headers)
        check("GET", "/lessons/", lambda v: isinstance(v, list), headers=headers)
    finally:
        check("POST", "/auth/logout", lambda v: isinstance(v, dict), headers=headers)
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--authenticated", action="store_true", help="Use a dedicated staging test account")
    parser.add_argument("--allow-local-http", action="store_true", help="Permit loopback HTTP for local testing")
    args = parser.parse_args()
    try:
        base = validate_base_url(args.base_url, args.allow_local_http)
        email = os.environ.get("CONFIDENCE_SMOKE_EMAIL") if args.authenticated else None
        password = os.environ.get("CONFIDENCE_SMOKE_PASSWORD") if args.authenticated else None
        if args.authenticated and (not email or not password):
            raise ValueError("Set both smoke-test credentials in the secure environment.")
        with httpx.Client(base_url=base + "/", timeout=15, follow_redirects=False) as client:
            checks = run_checks(client, email=email, password=password)
    except (ValueError, RuntimeError) as exc:
        print("Smoke check failed:", str(exc))
        return 1
    except httpx.HTTPError as exc:
        print("Smoke check failed (" + type(exc).__name__ + ").")
        return 1
    for check in checks:
        print("PASS", check)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
