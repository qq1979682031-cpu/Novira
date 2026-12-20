"""Non-blocking JSON transport for Novira model and retrieval requests."""
from __future__ import annotations

import asyncio


async def post_json(url, *, payload, timeout, headers=None, trust_env=False):
    """Buffer the response before closing the client, including on cancellation."""
    import httpx

    # Certificate discovery can read the filesystem and the Windows trust store.
    client = await asyncio.to_thread(
        httpx.AsyncClient, timeout=timeout, trust_env=trust_env
    )
    async with client:
        response = await client.post(url, json=payload, headers=headers)
        response.raise_for_status()
        return response.json()


async def completion(prompt, *, timeout, temperature=0, credentials=None,
                     trust_env=False, max_tokens=None, json_object=True):
    """Keep the chosen endpoint, credential and model from one configuration read."""
    if credentials is None:
        from model_source import resolve

        credentials = await asyncio.to_thread(resolve)
    key, base, model = credentials
    payload = {
        "model": model,
        "temperature": temperature,
        "messages": [{"role": "user", "content": prompt}],
    }
    if json_object:
        payload["response_format"] = {"type": "json_object"}
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    return await post_json(
        base.rstrip("/") + "/chat/completions",
        payload=payload,
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
        timeout=timeout,
        trust_env=trust_env,
    )


def in_worker(operation, /, *args, **kwargs):
    """Bridge only synchronous storage and review workers. Never wait on an event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError("Model request requires await or a synchronous worker")
    return asyncio.run(operation(*args, **kwargs))
