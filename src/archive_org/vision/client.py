"""OpenAI-compatible HTTP client for llama-server with multimodal vision+audio and schema enforcement."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple
import httpx
from pydantic import ValidationError

from archive_org.config import OmniConfig
from archive_org.vision.prep import PreparedFrame
from archive_org.vision.schemas import OmniAssetTag, get_omni_tag_json_schema


logger = logging.getLogger(__name__)


def clean_json_response(raw_text: str) -> str:
    """Strip markdown code block fences and trailing text from LLM response."""
    text = raw_text.strip()
    match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
    if match:
        text = match.group(1).strip()
    return text


class OmniClient:
    """Client for local Liquid LFM3 Omni 2B server running via llama-server."""

    def __init__(self, config: OmniConfig) -> None:
        self.config = config
        self.client = httpx.Client(
            timeout=float(config.timeout_sec),
            headers={"Content-Type": "application/json"},
        )
        self.audio_disabled_fallback = False

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> "OmniClient":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def generate_tags(
        self,
        system_prompt: str,
        user_prompt: str,
        frames: List[PreparedFrame],
        audio_b64: Optional[str] = None,
        retries: int = 1,
    ) -> Tuple[OmniAssetTag, Dict[str, Any], Dict[str, Any]]:
        """
        Send multimodal vision + audio request to llama-server.
        Returns (parsed_tag, raw_json_dict, metrics).
        Gracefully falls back to vision-only if server rejects input_audio.
        """
        endpoint = f"{self.config.server_url.rstrip('/')}/chat/completions"
        content: List[Dict[str, Any]] = [{"type": "text", "text": user_prompt}]

        # Add image frames
        for f in frames:
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{f.b64_data}"},
                }
            )

        # Add audio if present and not previously rejected by server
        audio_included = False
        if audio_b64 and not self.audio_disabled_fallback:
            content.append(
                {
                    "type": "input_audio",
                    "input_audio": {"data": audio_b64, "format": "wav"},
                }
            )
            audio_included = True

        payload: Dict[str, Any] = {
            "model": "Liquid-LFM3-Omni-2B",
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content},
            ],
            "temperature": 0.1,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "omni_asset_tag",
                    "strict": True,
                    "schema": get_omni_tag_json_schema(),
                },
            },
        }

        start_time = time.perf_counter()
        resp = None

        try:
            resp = self.client.post(endpoint, json=payload)
            resp.raise_for_status()
        except httpx.HTTPStatusError as err:
            status_code = err.response.status_code
            snippet = (err.response.text or "").strip()[:300]
            err_text = snippet.lower()

            # 1) Strip audio if server rejected audio or returned 400/500 with audio included
            if audio_included and ("audio" in err_text or status_code in (400, 500)):
                logger.warning(
                    "llama-server rejected multimodal audio request (HTTP %s: %s); retrying vision-only.",
                    status_code,
                    snippet,
                )
                self.audio_disabled_fallback = True
                content_vision_only = [item for item in content if item.get("type") != "input_audio"]
                payload["messages"][1]["content"] = content_vision_only
                try:
                    resp = self.client.post(endpoint, json=payload)
                    resp.raise_for_status()
                except httpx.HTTPStatusError as err2:
                    err = err2
                    status_code = err2.response.status_code
                    snippet = (err2.response.text or "").strip()[:300]
                    resp = None

            # 2) If still failing with 400/500 on multi-frame request, retry once with middle frame only
            if resp is None and status_code in (400, 500) and len(frames) > 1:
                mid_frame = frames[len(frames) // 2]
                logger.warning(
                    "llama-server rejected %d-frame request (HTTP %s: %s); retrying with middle frame only.",
                    len(frames),
                    status_code,
                    snippet,
                )
                content_single_frame = [
                    {"type": "text", "text": user_prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{mid_frame.b64_data}"},
                    },
                ]
                payload["messages"][1]["content"] = content_single_frame
                try:
                    resp = self.client.post(endpoint, json=payload)
                    resp.raise_for_status()
                except httpx.HTTPStatusError as err3:
                    s3 = err3.response.status_code
                    snip3 = (err3.response.text or "").strip()[:300]
                    raise RuntimeError(
                        f"llama-server HTTP {s3} after middle-frame fallback: {snip3}"
                    ) from err3

            if resp is None:
                raise RuntimeError(f"llama-server HTTP {status_code}: {snippet}") from err
        except Exception:
            raise

        latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
        resp_data = resp.json()

        # Extract completion content
        choices = resp_data.get("choices", [])
        if not choices:
            raise ValueError("llama-server returned empty choices array")

        raw_content = choices[0].get("message", {}).get("content", "")
        cleaned_text = clean_json_response(raw_content)

        parsed_json = None
        try:
            parsed_json = json.loads(cleaned_text)
            tag = OmniAssetTag.model_validate(parsed_json)
        except (json.JSONDecodeError, ValidationError) as e:
            if retries > 0:
                # Attempt 1 repair attempt
                repair_prompt = f"The previous response was invalid JSON or schema: {e}. Return ONLY the strict JSON adhering to the schema."
                return self.generate_tags(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt + "\n\n" + repair_prompt,
                    frames=frames,
                    audio_b64=audio_b64 if not self.audio_disabled_fallback else None,
                    retries=retries - 1,
                )
            raise ValueError(f"Failed to parse valid OmniAssetTag JSON: {cleaned_text}") from e

        usage = resp_data.get("usage", {})
        metrics = {
            "latency_ms": latency_ms,
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
            "audio_included": audio_included and not self.audio_disabled_fallback,
        }

        return tag, parsed_json, metrics
