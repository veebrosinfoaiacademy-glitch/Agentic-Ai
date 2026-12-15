"""A local Ollama server, shaped like the Groq SDK client.

GroqService only uses `client.chat.completions.create(...)` and `client.close()`,
so this provides exactly that over Ollama's OpenAI-compatible endpoint. Nothing
leaves the machine when OLLAMA_BASE_URL points at localhost.
"""

import logging
from types import SimpleNamespace

import httpx

from app.config import settings
from app.utils.errors import AppError

logger = logging.getLogger("app.ollama")


class OllamaClient:
    def __init__(self) -> None:
        self._http = httpx.Client(
            base_url=settings.OLLAMA_BASE_URL.rstrip("/"),
            timeout=settings.OLLAMA_TIMEOUT_SECONDS,
            # A proxy from the environment must not see local prompts.
            trust_env=False,
        )
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(
        self,
        model: str,
        messages: list[dict],
        temperature: float,
        max_completion_tokens: int,
        tools: list[dict] | None = None,
        response_format: dict | None = None,
    ) -> SimpleNamespace:
        body: dict = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_completion_tokens,
        }
        if tools:
            body["tools"] = tools
        if response_format:
            body["response_format"] = response_format
        if settings.OLLAMA_REASONING_EFFORT:
            body["reasoning_effort"] = settings.OLLAMA_REASONING_EFFORT

        try:
            response = self._http.post("/v1/chat/completions", json=body)
            response.raise_for_status()
            data = response.json()
            choices = [
                SimpleNamespace(message=self._message(choice["message"]))
                for choice in data.get("choices") or []
            ]
        except httpx.TimeoutException:
            raise AppError("AI_PROVIDER_TIMEOUT", "The local model timed out. Please try again.", 504) from None
        except httpx.ConnectError:
            raise AppError(
                "AI_PROVIDER_ERROR", "Cannot reach Ollama. Check that it is running.", 502
            ) from None
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                logger.error("Ollama model '%s' not found - run: ollama pull %s", model, model)
                raise AppError("AI_MODEL_UNAVAILABLE", "The configured AI model is unavailable", 503) from None
            logger.error("Ollama returned HTTP %s", exc.response.status_code)
            raise AppError("AI_PROVIDER_ERROR", "The local model could not process the request", 502) from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            logger.error("Ollama request failed (%s)", type(exc).__name__)
            raise AppError("AI_PROVIDER_ERROR", "The local model returned an unusable response", 502) from None

        usage = data.get("usage") or {}
        return SimpleNamespace(
            choices=choices, model=data.get("model", model), usage=SimpleNamespace(**usage)
        )

    @staticmethod
    def _message(message: dict) -> SimpleNamespace:
        calls = [
            SimpleNamespace(
                id=call.get("id") or f"call_{index}",
                function=SimpleNamespace(
                    name=call["function"]["name"], arguments=call["function"].get("arguments") or "{}"
                ),
            )
            for index, call in enumerate(message.get("tool_calls") or [])
        ]
        return SimpleNamespace(content=message.get("content"), tool_calls=calls)

    def close(self) -> None:
        self._http.close()
