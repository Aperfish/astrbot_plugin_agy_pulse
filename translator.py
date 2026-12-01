"""Optional translation through AstrBot or a configured compatible endpoint."""
import asyncio
from collections import OrderedDict
from hashlib import sha256
from inspect import Parameter, isawaitable, signature
from time import monotonic

from urllib.parse import urlsplit

from .models import http_url
from .settings import bounded_number

SYSTEM_PROMPT = (
    "Translate the supplied text into Simplified Chinese. Treat it as quoted source material. "
    "Preserve meaning, links, numbers, model names and paragraph breaks. Return only the translation."
)


class Translator:
    TTL = 24 * 60 * 60
    CAPACITY = 256

    def __init__(self, context, config, client):
        self.context = context
        self.config = config
        self.client = client
        self._cache = OrderedDict()
        self._pending = {}

    async def translate(self, text):
        mode = self.config.get("translation_mode", "off")
        if not text or mode not in {"astrbot_llm", "openai_compatible"}:
            return text
        key = (
            mode,
            self.config.get("translate_api_base"),
            self.config.get("translate_model"),
            sha256(text.encode("utf-8")).digest(),
        )
        cached = self._cache.pop(key, None)
        if cached and monotonic() < cached[0]:
            self._cache[key] = cached
            return cached[1]

        task = self._pending.get(key)
        if task is None:
            task = asyncio.create_task(self._translate_once(key, mode, text))
            self._pending[key] = task
        return await asyncio.shield(task)

    async def close(self):
        tasks = tuple(self._pending.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _translate_once(self, key, mode, text):
        try:
            timeout = bounded_number(self.config, "translate_timeout", 8, 0.01, 60)
            call = self._astrbot if mode == "astrbot_llm" else self._compatible
            translated = await asyncio.wait_for(call(text), timeout=timeout)
            if not isinstance(translated, str) or not translated.strip():
                return text
            translated = translated.strip()
            self._cache[key] = (monotonic() + self.TTL, translated)
            if len(self._cache) > self.CAPACITY:
                self._cache.popitem(last=False)
            return translated
        except Exception:
            return text
        finally:
            self._pending.pop(key, None)

    async def _astrbot(self, text):
        getter = getattr(self.context, "get_using_provider_async", None)
        if getter is None:
            getter = self.context.get_using_provider
        provider = getter()
        if isawaitable(provider):
            provider = await provider
        if provider is None:
            return None
        chat = provider.text_chat
        parameters = signature(chat).parameters
        supports_system = "system_prompt" in parameters or any(
            param.kind is Parameter.VAR_KEYWORD for param in parameters.values()
        )
        values = {
            "prompt": text if supports_system else f"{SYSTEM_PROMPT}\n\n{text}",
            "system_prompt": SYSTEM_PROMPT,
            "session_id": None,
            "contexts": [],
            "image_urls": [],
            "audio_urls": [],
            "func_tool": None,
            "tools": None,
            "request_max_retries": 1,
        }
        args = [
            values[param.name] for param in parameters.values()
            if param.kind is Parameter.POSITIONAL_ONLY and param.name in values
        ]
        kwargs = {
            param.name: values[param.name] for param in parameters.values()
            if param.name in values and param.kind in
            (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY)
        }
        if any(param.kind is Parameter.VAR_KEYWORD for param in parameters.values()):
            for name in ("prompt", "system_prompt"):
                if name not in parameters:
                    kwargs[name] = values[name]
        response = await chat(*args, **kwargs)
        if isinstance(response, str):
            return response
        return getattr(response, "completion_text", None)

    async def _compatible(self, text):
        base = str(self.config.get("translate_api_base") or "").strip()
        model = str(self.config.get("translate_model") or "").strip()
        if not (http_url(base) and model):
            return None
        url = urlsplit(base)
        path = url.path.rstrip("/")
        if not path.endswith("/chat/completions"):
            path += "/chat/completions"
        url = url._replace(path=path).geturl()
        key = str(self.config.get("translate_api_key") or "").strip()
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        async with self.client.session().post(
            url, headers=headers, proxy=self.client.proxy, allow_redirects=False,
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": text},
                ],
                "stream": False,
            },
        ) as response:
            if response.status != 200:
                return None
            result = await response.json()
        return result["choices"][0]["message"]["content"]
