"""HTTP client for the support API. The dashboard does not open the database."""

import os
from pathlib import Path

import httpx

DEFAULT_API_URL = "http://127.0.0.1:8000"
ROOT = Path(__file__).resolve().parents[1]


class ApiError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def api_base_url() -> str:
    configured = os.environ.get("API_BASE_URL", "").strip()
    if configured:
        return configured.rstrip("/")
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("API_BASE_URL="):
                value = line.split("=", 1)[1].strip().rstrip("/")
                if value:
                    return value
    return DEFAULT_API_URL


def request(method: str, path: str, *, json: dict | None = None, params: dict | None = None, timeout: float = 30):
    try:
        response = httpx.request(
            method,
            f"{api_base_url()}{path}",
            json=json,
            params={key: value for key, value in (params or {}).items() if value not in (None, "")},
            timeout=timeout,
        )
    except httpx.HTTPError as exc:
        raise ApiError(0, f"The API at {api_base_url()} is not reachable.") from exc
    if response.status_code >= 400:
        raise ApiError(response.status_code, _detail(response))
    if response.status_code == 204 or not response.content:
        return None
    return response.json()


def _detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return "The API returned an unexpected response."
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):
        messages = []
        for item in detail:
            if isinstance(item, dict) and item.get("msg"):
                messages.append(str(item["msg"]))
        if messages:
            return " ".join(messages)
    return "The request was rejected."
