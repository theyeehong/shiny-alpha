"""Send a completed backtest and its PDFs to a configured Telegram chat."""

from contextlib import contextmanager
from dataclasses import dataclass
from html import escape
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from shiny_alpha.core.config import read_env


class TelegramDeliveryError(RuntimeError):
    pass


@dataclass(frozen=True, repr=False)
class TelegramSettings:
    token: str
    chat_id: str

    @classmethod
    def from_environment(cls, env_path: Path | None = None):
        token_key = "SHINY_ALPHA_TELEGRAM_BOT_TOKEN"
        chat_key = "SHINY_ALPHA_TELEGRAM_CHAT_ID"
        missing = {token_key, chat_key} - os.environ.keys()
        file_values = {}
        if env_path is not None and missing:
            try:
                file_values = read_env(env_path, keys=missing)
            except (OSError, ValueError):
                raise TelegramDeliveryError("Could not read Telegram settings from code/.env.") from None
        token = os.getenv(token_key, file_values.get(token_key, "")).strip()
        chat = os.getenv(chat_key, file_values.get(chat_key, "")).strip()
        if not token and not chat:
            return None
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            raise TelegramDeliveryError(f"Set a valid {token_key} in code/.env or the shell.")
        if not re.fullmatch(r"-?[0-9]+", chat):
            raise TelegramDeliveryError(f"Set the numeric {chat_key} in code/.env or the shell.")
        return cls(token, chat)


def _post(connection, settings, endpoint, body, content_type):
    connection.request("POST", f"/bot{settings.token}/{endpoint}", body=body,
                       headers={"Content-Type": content_type})
    reply = connection.getresponse()
    if reply.status != 200:
        raise TelegramDeliveryError(f"Telegram rejected delivery (HTTP {reply.status}).")
    payload = json.loads(reply.read())
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise TelegramDeliveryError("Telegram did not confirm delivery.")
    return payload.get("result")


@contextmanager
def _telegram_connection():
    connection = HTTPSConnection("api.telegram.org", timeout=90)
    try:
        yield connection
    except (HTTPException, OSError, ValueError):
        # Protocol errors may contain the token-bearing URL.
        raise TelegramDeliveryError(
            "Telegram delivery could not be confirmed. Check the chat before resending."
        ) from None
    finally:
        connection.close()


def _send_message(connection, settings, text):
    # Leave room for astral characters even on UTF-16 length limits.
    for offset in range(0, len(text), 2000):
        message = json.dumps({"chat_id": settings.chat_id, "parse_mode": "HTML",
                              "text": f"<pre>{escape(text[offset:offset + 2000], quote=False)}</pre>"})
        result = _post(connection, settings, "sendMessage", message.encode(), "application/json")
        if not isinstance(result, dict):
            raise TelegramDeliveryError("Telegram did not confirm the text message.")


def send_backtest_message(settings, message):
    with _telegram_connection() as connection:
        _send_message(connection, settings, message)


def _send_album(connection, settings, documents, caption):
    boundary = uuid4().hex
    media = [{"type": "document", "media": f"attach://report_{index}"}
             for index, _ in enumerate(documents)]
    if caption:
        media[0]["caption"] = caption[:1024]
    body = bytearray()

    def append_field(name, content, file_name=None):
        body.extend(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"".encode())
        if file_name:
            body.extend(f"; filename=\"{file_name}\"\r\nContent-Type: application/pdf".encode())
        body.extend(b"\r\n\r\n")
        body.extend(content)
        body.extend(b"\r\n")

    append_field("chat_id", settings.chat_id.encode())
    append_field("media", json.dumps(media).encode())
    for index, (name, path) in enumerate(documents):
        append_field(f"report_{index}", path.read_bytes(), name)
    body.extend(f"--{boundary}--\r\n".encode())

    result = _post(connection, settings, "sendMediaGroup", body, f"multipart/form-data; boundary={boundary}")
    if not isinstance(result, list) or len(result) != len(documents):
        raise TelegramDeliveryError("Telegram did not confirm every PDF.")


def send_backtest_pdfs(settings, documents, *, command, caption):
    """Send command text first, then one or more ordered document albums."""
    if len(documents) < 2:
        raise ValueError("Telegram document albums require at least 2 files.")
    for name, path in documents:
        if path.stat().st_size > 50_000_000:
            raise TelegramDeliveryError(f"{name} exceeds Telegram's 50 MB upload limit.")
    with _telegram_connection() as connection:
        _send_message(connection, settings, command)
        offset = 0
        while offset < len(documents):
            remaining = len(documents) - offset
            size = 9 if remaining == 11 else min(10, remaining)
            _send_album(connection, settings, documents[offset:offset + size], caption if not offset else None)
            offset += size
