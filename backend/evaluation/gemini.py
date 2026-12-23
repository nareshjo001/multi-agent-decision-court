"""Fixed Google Developer API transport for the benchmark's free-tier experiment."""
from datetime import timezone
from email.utils import parsedate_to_datetime
import math
import re
import time

import httpx

from app.services.llm_provider import BaseLLMProvider, LLMResponse

MODEL = "gemini-3.5-flash-lite"
URL = "https://generativelanguage.googleapis.com/v1beta/models/" + MODEL + ":generateContent"


class Retry(Exception):
    def __init__(self, status, delay=0, daily=False):
        super().__init__(status)
        self.status, self.delay, self.daily = status, delay, daily


def retry_info(response):
    """Respect the longer of HTTP Retry-After and google.rpc.RetryInfo. Never log bodies."""
    value = response.headers.get("retry-after", "")
    delay = 0
    try:
        if value.isdigit():
            delay = int(value)
        elif value:
            stamp = parsedate_to_datetime(value)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            delay = max(0, math.ceil(stamp.timestamp() - time.time()))
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        error = response.json()["error"]
    except (ValueError, KeyError, TypeError):
        error = {}
    daily = False
    if isinstance(error, dict):
        text = str(error).lower()
        daily = any(marker in text for marker in ("perday", "per day", "per_day", "daily"))
        if re.search(r"\blimit:\s*0\b", text):
            raise ValueError("No free quota available for this project and model")
        for detail in error.get("details") or []:
            if isinstance(detail, dict):
                match = re.fullmatch(r"(\d+(?:\.\d+)?)s", str(detail.get("retryDelay")))
                if match:
                    delay = max(delay, math.ceil(float(match[1])))
    return Retry(response.status_code, delay, daily)


def payload(messages, maximum):
    if (not messages or messages[0].role != "system" or len(messages) < 2
            or any(m.role != "user" for m in messages[1:])):
        raise ValueError("Unexpected benchmark role")
    return dict(systemInstruction={"parts": [{"text": messages[0].content}]},
                contents=[dict(role="user", parts=[dict(text=m.content) for m in messages[1:]])],
                generationConfig=dict(responseMimeType="application/json", maxOutputTokens=maximum))


def parse(data, maximum):
    version = data.get("modelVersion", "")
    if version != MODEL and not re.fullmatch(re.escape(MODEL) + r"-\d{3}", version):
        raise ValueError("Unexpected model version")
    choices = data["candidates"]
    if len(choices) != 1 or choices[0].get("finishReason") != "STOP":
        raise ValueError("Blocked or incomplete answer")
    text = "".join(part["text"] for part in choices[0]["content"]["parts"]
                   if not part.get("thought"))
    usage = data["usageMetadata"]
    incoming, visible, thinking, total = (usage.get("promptTokenCount"), usage.get("candidatesTokenCount"),
                                          usage.get("thoughtsTokenCount", 0), usage.get("totalTokenCount"))
    if (not text.strip() or any(type(n) is not int or n < 0 for n in (incoming, visible, thinking, total))
            or not incoming or not visible or incoming + visible + thinking != total or total-incoming > maximum):
        raise ValueError("Missing or inconsistent Gemini result")
    return LLMResponse(provider="gemini", model=MODEL, content=text,
                       usage=dict(prompt_tokens=incoming, completion_tokens=total-incoming,
                                  total_tokens=total, thinking_tokens=thinking, version=version))


class GeminiTrial(BaseLLMProvider):
    base_url = URL

    async def generate_text(self, messages, temperature=None, max_tokens=None, model_override=None):
        if self.model_name != MODEL or model_override or not self.api_key or not max_tokens:
            raise ValueError("Invalid Gemini configuration")
        async with httpx.AsyncClient(timeout=45, trust_env=False, follow_redirects=False) as client:
            response = await client.post(URL, headers={"x-goog-api-key": self.api_key},
                                         json=payload(messages, max_tokens))
        if response.status_code in (429, 500, 502, 503, 504):
            raise retry_info(response)
        if response.status_code != 200:
            raise ValueError(f"Gemini HTTP {response.status_code}")
        reply = parse(response.json(), max_tokens)
        if self.api_key in reply.content:
            raise ValueError("Unexpected credential in response")
        return reply
