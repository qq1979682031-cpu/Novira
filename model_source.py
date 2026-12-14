"""Resolve one explicitly selected background text model and its own source."""

import json
import paths


def config_path():
    """Return the AstrBot configuration beside this installation."""
    return paths.ASTROBOT_ROOT / "data" / "cmd_config.json"


def records():
    """Resolve model and matching credentials without assuming provider names.

    Returns:
        Source and provider records for the selected text model.

    Raises:
        ValueError: The selected model or its credentials cannot be resolved.
    """
    cfg = json.loads(config_path().read_text(encoding="utf-8-sig"))
    try:
        plugin = json.loads(paths.PLUGIN_CONFIG.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        plugin = {}
    selected = str(plugin.get("background_provider_id") or "")
    pool = (cfg.get("provider_settings") or {}).get("provider_pool") or []
    if isinstance(pool, str):
        pool = [pool]
    if not selected:
        try:
            runtime = json.loads(
                (paths.PLUGIN_DATA_DIR / "settings_runtime.json").read_text(
                    encoding="utf-8-sig"
                )
            )
            selected = str(runtime.get("chat_provider_id") or "")
        except (OSError, ValueError):
            pass
    if not selected and pool:
        first = str(pool[0].get("id") if isinstance(pool[0], dict) else pool[0])
        selected = first if first != "*" else ""
    models = [
        p
        for p in cfg.get("provider", [])
        if p.get("model")
        and p.get("provider_source_id")
        and p.get("enable", True)
        and p.get("type")
        not in ("openai_whisper_api", "openai_tts_api", "openai_embedding")
    ]
    if selected:
        models = [p for p in models if p.get("id") == selected]
    elif len(models) != 1:
        raise ValueError("background_model_not_configured")
    if not models:
        raise ValueError("background_model_not_configured")
    provider = models[0]
    source = next(
        (
            s
            for s in cfg.get("provider_sources", [])
            if s.get("id") == provider.get("provider_source_id")
        ),
        None,
    )
    if not source:
        raise ValueError("background_model_source_missing")
    keys = source.get("key")
    key = (
        keys[0]
        if isinstance(keys, list) and keys
        else keys
        if isinstance(keys, str)
        else ""
    )
    if not key or not source.get("api_base"):
        raise ValueError("background_model_credentials_missing")
    source = dict(source, key=[key])
    return source, provider


def resolve():
    """Return the selected key, endpoint and model as one matched tuple."""
    source, provider = records()
    return source["key"][0], source["api_base"].rstrip("/"), provider["model"]
