"""GitHub transport shared by the review subprocess and its fallback."""

from __future__ import annotations

import json
from collections.abc import Callable
from email.message import Message
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from urllib.error import HTTPError, URLError
from urllib.request import Request

BOT_LOGIN = "lintro-review[bot]"
COMMENT_URL = "https://git.example.org/owner/name/pull/7#issuecomment-"


def fake_github(
    path: Path,
    *,
    case: str = "success",
    create_id: int | None = None,
) -> Callable[..., MagicMock]:
    """Persist GitHub responses across a killed child and its fallback.

    Args:
        path: Comment store.
        case: Simulated API behavior.
        create_id: Force an id to model concurrent creates.

    Returns:
        Fake HTTP transport.
    """

    def respond(request: Request, **kwargs: Any) -> MagicMock:
        response = MagicMock(status=200)
        response.__enter__.return_value = response
        comments = json.loads(path.read_text()) if path.exists() else []
        if request.get_method() in {"PATCH", "DELETE"}:
            _check_edit(request=request, comments=comments, case=case)
        if request.full_url.endswith("/graphql"):
            payload: Any = {
                "data": {"viewer": {"login": "lintro-review", "__typename": "Bot"}},
            }
            if "refused" in case:
                payload = {
                    "errors": [{"message": "Resource not accessible by integration"}],
                }
        elif request.get_method() == "GET":
            payload = comments
        elif case == "timeout":
            raise URLError("private network error")
        elif "reject" in case or case == "ambiguous":
            raise HTTPError(
                request.full_url,
                503 if case == "ambiguous" else 422,
                "Rejected",
                Message(),
                BytesIO(b'{"message":"private error"}'),
            )
        elif request.get_method() == "DELETE":
            key = int(request.full_url.split("/")[-1])
            path.write_text(
                json.dumps([item for item in comments if item["id"] != key]),
            )
            payload = {}
        else:
            if not isinstance(request.data, bytes):
                raise ValueError("Expected an encoded JSON request")
            body = json.loads(request.data)["body"]
            if request.get_method() == "PATCH":
                key = int(request.full_url.split("/")[-1])
                payload = next(item for item in comments if item["id"] == key)
                payload["body"] = body
            else:
                key = create_id or max((item["id"] for item in comments), default=0) + 1
                payload = {
                    "id": key,
                    "html_url": f"{COMMENT_URL}{key}",
                    "body": body,
                    "user": {"login": BOT_LOGIN},
                }
                comments.append(payload)
            path.write_text(json.dumps(comments))
        if "no-login" in case and isinstance(payload, dict):
            payload.pop("user", None)
        response.read.return_value = json.dumps(payload).encode()
        return response

    return respond


def _check_edit(*, request: Request, comments: list[dict[str, Any]], case: str) -> None:
    """Simulate a refused edit or another account's protected comment.

    Args:
        request: Comment edit or deletion.
        comments: Stored comments.
        case: API behavior.

    Raises:
        HTTPError: When the edit is forbidden or the target has disappeared.
    """
    key = int(request.full_url.split("/")[-1])
    target = next(item for item in comments if item["id"] == key)
    foreign = target.get("user", {}).get("login") != BOT_LOGIN
    if ("protected" in case and foreign) or "deny-edit" in case:
        code = 404 if "404" in case else 403
        raise HTTPError(request.full_url, code, "Refused", Message(), BytesIO())
