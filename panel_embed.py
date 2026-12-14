"""Short-lived signed sessions for authenticated AstrBot plugin frames."""

import base64
import hashlib
import hmac
import json
import secrets
import time

import paths


def issue() -> str:
    """Issue a temporary panel session after dashboard authentication.

    Returns:
        A signed 30-minute token containing no persistent access secret.
    """
    target = paths.PLUGIN_DATA_DIR / "panel_access.key"
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("x", encoding="utf-8") as stream:
            stream.write(secrets.token_urlsafe(32))
    except FileExistsError:
        pass
    key = target.read_text(encoding="utf-8").strip()
    if len(key) < 32:
        raise ValueError("panel_access_key_invalid")
    body = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "purpose": "astrbot-frame",
                    "exp": int(time.time()) + 1800,
                    "nonce": secrets.token_hex(12),
                }
            ).encode()
        )
        .decode()
        .rstrip("=")
    )
    return (
        body + "." + hmac.new(key.encode(), body.encode(), hashlib.sha256).hexdigest()
    )


def valid(token: str, now: float | None = None) -> bool:
    """Verify session purpose, signature and expiration without side effects.

    Args:
        token: Temporary session supplied by the embedded panel.
        now: Optional clock value for deterministic verification.

    Returns:
        Whether the signed frame session is still valid.
    """
    try:
        body, signature = token.split(".", 1)
        key = (
            (paths.PLUGIN_DATA_DIR / "panel_access.key")
            .read_text(encoding="utf-8")
            .strip()
        )
        expected = hmac.new(key.encode(), body.encode(), hashlib.sha256).hexdigest()
        if len(key) < 32 or not hmac.compare_digest(signature, expected):
            return False
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        timestamp = time.time() if now is None else now
        return (
            data.get("purpose") == "astrbot-frame"
            and timestamp < data["exp"] <= timestamp + 1800
        )
    except (OSError, ValueError, TypeError, KeyError):
        return False
