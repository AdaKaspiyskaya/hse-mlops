import asyncio
import json
import os
import ssl
import time
import uuid

import httpx


class ModelError(Exception):
    pass


class ModelLimit(ModelError):
    pass


class LLM:
    def __init__(self):
        self.provider = os.getenv("LLM_PROVIDER", "gigachat")
        self.base_url = os.getenv("LLM_BASE_URL", "https://api.giga.chat/v1").rstrip("/")
        self.model = os.getenv("LLM_MODEL", "GigaChat-2")
        ca = os.getenv("LLM_CA_FILE")
        self.ssl = ssl.create_default_context()
        if ca:
            self.ssl.load_verify_locations(cafile=ca)
        self.token = ""
        self.expires = 0
        self.auth_lock = asyncio.Lock()
        self.semaphore = asyncio.Semaphore(int(os.getenv("LLM_CONCURRENCY", "1")))

    async def authorization(self):
        if self.provider != "gigachat":
            key = os.getenv("LLM_API_KEY", "")
            if not key:
                raise ModelError("LLM_API_KEY is not configured")
            return key
        async with self.auth_lock:
            if self.token and time.time() < self.expires - 30:
                return self.token
            credentials = os.getenv("GIGACHAT_CREDENTIALS", "")
            if not credentials:
                raise ModelError("GIGACHAT_CREDENTIALS is not configured")
            async with httpx.AsyncClient(verify=self.ssl, timeout=15) as client:
                response = await client.post(
                    os.getenv("GIGACHAT_AUTH_URL", "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"),
                    headers={"Authorization": "Basic " + credentials, "RqUID": str(uuid.uuid4())},
                    data={"scope": os.getenv("GIGACHAT_SCOPE", "GIGACHAT_API_PERS")},
                )
                response.raise_for_status()
                data = response.json()
                self.token = data["access_token"]
                self.expires = data["expires_at"] / 1000
                return self.token

    async def health(self):
        try:
            token = await self.authorization()
            async with httpx.AsyncClient(verify=self.ssl, timeout=15) as client:
                response = await client.get(self.base_url + "/models", headers={"Authorization": "Bearer " + token})
                response.raise_for_status()
                models = [m.get("id") for m in response.json().get("data", [])]
                return {"status": "available", "model": self.model, "model_listed": self.model in models}
        except Exception as exc:
            # Never include headers, request objects or full provider response in diagnostic output.
            return {"status": "unavailable", "reason": str(exc) if isinstance(exc, ModelError) else type(exc).__name__}

    async def stream(self, messages, config, tr, purpose):
        if len(tr.data["llm"]) >= config["max_llm_calls"]:
            raise ModelLimit("Maximum model calls reached")
        raw = json.dumps(messages, ensure_ascii=False)
        if len(raw) > config["max_input_chars"]:
            raise ModelLimit("Model input budget exceeded")
        for attempt in range(config["retry_attempts"] + 1):
            if len(tr.data["llm"]) >= config["max_llm_calls"]:
                raise ModelLimit("Maximum model calls reached")
            measurement = {"purpose": purpose, "model": self.model, "provider": self.provider,
                "prompt_version": config["prompt_version"], "attempt": attempt,
                "temperature": config["temperature"], "max_output_tokens": config["max_output_tokens"],
                "context": messages, "state": "running", "first_token_seconds": None}
            tr.data["llm"].append(measurement)
            started = time.perf_counter()
            emitted, output, usage = False, "", None
            measurement["finish_reasons"] = []
            try:
                token = await self.authorization()
                measurement["authorization_seconds"] = time.perf_counter() - started
                queue_started = time.perf_counter()
                async with self.semaphore:
                    provider_started = time.perf_counter()
                    measurement["queue_seconds"] = provider_started - queue_started
                    async with httpx.AsyncClient(verify=self.ssl, timeout=config["provider_timeout_seconds"]) as client:
                        payload = {"model": self.model, "messages": messages, "stream": True,
                                   "temperature": config["temperature"], "max_tokens": config["max_output_tokens"]}
                        if config.get("response_schema") and self.provider == "gigachat":
                            payload["response_format"] = {"type":"json_schema", "schema":config["response_schema"], "strict":True}
                        if self.provider not in {"gigachat", "ollama"}:
                            payload["stream_options"] = {"include_usage": True}
                        with tr.span("llm." + purpose):
                            async with client.stream("POST", self.base_url + "/chat/completions", json=payload,
                                                     headers={"Authorization": "Bearer " + token}) as response:
                                response.raise_for_status()
                                async for line in response.aiter_lines():
                                    if not line.startswith("data:"):
                                        continue
                                    value = line[5:].strip()
                                    if value == "[DONE]":
                                        break
                                    if not value:
                                        continue
                                    item = json.loads(value)
                                    if item.get("model"):
                                        measurement["served_model"] = item["model"]
                                    if item.get("usage"):
                                        usage = item["usage"]
                                    for choice in item.get("choices", []):
                                        if choice.get("finish_reason"):
                                            measurement["finish_reasons"].append(choice["finish_reason"])
                                        text = choice.get("delta", {}).get("content") or ""
                                        if text:
                                            if not emitted:
                                                measurement["first_token_seconds"] = time.perf_counter() - started
                                                measurement["provider_first_token_seconds"] = time.perf_counter() - provider_started
                                            emitted = True
                                            output += text
                                            yield text
                if not emitted:
                    raise ModelError("Provider returned no content")
                measurement["state"] = "completed"
                return
            except (asyncio.CancelledError, GeneratorExit):
                measurement["state"] = "cancelled"
                raise
            except Exception as exc:
                measurement["state"] = "failed"
                measurement["error_type"] = type(exc).__name__
                status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                measurement["http_status"] = status
                retryable = isinstance(exc, (httpx.TimeoutException, httpx.TransportError)) or status == 429 or (status and status >= 500)
                # Never splice a restarted generation onto already streamed text.
                if emitted or not retryable or attempt == config["retry_attempts"]:
                    raise ModelError(f"Model request failed ({type(exc).__name__}, status={status})") from exc
                retry_after = exc.response.headers.get("Retry-After", "") if isinstance(exc, httpx.HTTPStatusError) else ""
                delay = min(float(retry_after), 10) if retry_after.isdigit() else min(2 ** attempt, 4)
                tr.event("model_retry", attempt=attempt, status=status, delay_seconds=delay)
                await asyncio.sleep(delay)
            finally:
                measurement["duration_seconds"] = time.perf_counter() - started
                measurement["output"] = output
                measurement["input_tokens"] = usage.get("prompt_tokens", 0) if usage else (len(raw) + 2) // 3
                measurement["output_tokens"] = usage.get("completion_tokens", 0) if usage else (len(output) + 2) // 3
                measurement["tokens_source"] = "provider" if usage else "local_character_estimate_not_tokenizer"
                pin, pout = config["price_input_per_million"], config["price_output_per_million"]
                measurement["cost"] = (measurement["input_tokens"] * pin + measurement["output_tokens"] * pout) / 1e6 if pin is not None and pout is not None else None

    async def complete(self, messages, config, tr, purpose="plan"):
        return "".join([part async for part in self.stream(messages, config, tr, purpose)])
