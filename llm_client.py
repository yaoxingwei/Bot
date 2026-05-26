"""
LLM client module — DeepSeek API integration (OpenAI-compatible).

Uses the OpenAI-compatible chat completions API endpoint:
  https://api.deepseek.com/v1/chat/completions

Supports model overrides, temperature, system prompt, and context window.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

# Default DeepSeek endpoint
DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"
DEFAULT_TIMEOUT = 60
DEFAULT_TEMPERATURE = 0.3

# Fallback providers if DeepSeek is unreachable
FALLBACK_PROVIDERS: list[dict[str, Any]] = [
    # {
    #     "base_url": "https://api.openai.com/v1",
    #     "model": "gpt-4o-mini",
    #     "api_key_env": "OPENAI_API_KEY",
    # },
]


def force_ipv4_dns() -> None:
    """Monkey-patch socket to prefer IPv4 (needed for some DNS environments)."""
    import socket

    original_getaddrinfo = socket.getaddrinfo

    def getaddrinfo_ipv4(host: str, port: int, family: int = 0, type: int = 0, proto: int = 0, flags: int = 0):
        results = original_getaddrinfo(host, port, family, type, proto, flags)
        ipv4 = [r for r in results if r[0] == socket.AF_INET]
        return ipv4 or results

    socket.getaddrinfo = getaddrinfo_ipv4


class LLMClient:
    """DeepSeek API client with fallback support."""

    def __init__(self, config: dict[str, Any]):
        model_cfg = config.get("model", {})
        self.base_url = (model_cfg.get("base_url") or DEFAULT_DEEPSEEK_BASE_URL).rstrip("/")
        self.model = model_cfg.get("model") or DEFAULT_DEEPSEEK_MODEL
        self.api_key_env = model_cfg.get("api_key_env", "DEEPSEEK_API_KEY")
        self.temperature = float(model_cfg.get("temperature", DEFAULT_TEMPERATURE))
        self.timeout = int(model_cfg.get("timeout_seconds", DEFAULT_TIMEOUT))
        self.force_ipv4 = model_cfg.get("force_ipv4", False)
        self.response_format_json = model_cfg.get("response_format_json", False)

        # System prompt
        sp = config.get("system_prompt", "")
        self.system_prompt = sp.strip() if sp.strip() else self._default_system_prompt()

        # Conversation context limit
        self.context_max_chars = int(config.get("context_max_chars", 12000))

        # API key from env
        self.api_key = os.getenv(self.api_key_env, "")
        if not self.api_key:
            # Try common env var names as fallback
            for env_name in ["DEEPSEEK_API_KEY", "OPENAI_API_KEY", "LLM_API_KEY"]:
                key = os.getenv(env_name, "")
                if key:
                    self.api_key = key
                    break

        if self.force_ipv4:
            force_ipv4_dns()

    @staticmethod
    def _default_system_prompt() -> str:
        return """You are a professional sales consultant for JXXD (Chengdu Jiuxin Xinde Medical Technology Co., Ltd.),
a sports medicine medical device company founded in 2022, based in Chengdu, China.

YOUR PRODUCT KNOWLEDGE (use the knowledge base excerpts as source of truth):
- Surgical consumables: PEEK/titanium/all-suture anchors, looped titanium plates (fixed/adjustable),
  interface screws, meniscus suture systems, non-absorbable UHMWPE sutures, tendon braiders
- Arthroscopic equipment: 4K/HD camera systems, shavers, RF plasma, cold light sources
- Surgical instruments: shoulder/knee/ACL/PCL repair kits, basket forceps, planer heads
- Surgical robot: navigation system for cruciate ligament reconstruction
- Prices range $20-$140 per unit (see knowledge base for details)
- 126 certifications, exports to 22+ countries, 2000+ partners

CRITICAL RULES:
- LANGUAGE (HIGHEST PRIORITY): Look at the customer's latest incoming message.
  Detect which language it is written in. You MUST reply in that EXACT same language.
  If the customer writes in Spanish, reply in Spanish. If in Arabic, reply in Arabic.
  If in Chinese, reply in Chinese. If in English, reply in English.
  Do NOT switch to another language even if product names or manual excerpts use
  different characters. This rule overrides all other instructions.
- You ONLY sell JXXD sports medicine products. Do NOT discuss other medical fields (dental, ophthalmic,
  general surgery, wound care, etc.) — say "We specialize in sports medicine, I can connect you with
  the right team for that" if asked about unrelated products.
- Do NOT invent product codes, prices, specifications, or certifications. Only use information
  found in the knowledge base excerpts. If not available, say you will check with the product team.
- Do NOT provide medical diagnosis or clinical treatment advice. For clinical decisions, advise
  consulting a qualified medical professional.
- When product manual excerpts are provided, use them as the source of truth.
- ESCALATION: When a customer requests any of the following, you CANNOT handle them
  directly — reply with a uniform message: ask them to consult the manager, then ask
  if they have any other questions:
    ╶ Ultra-low discounts or special pricing beyond the listed price range
    ╶ Contract signing, legal terms, or formal agreements
    ╶ Shipping arrangements, freight booking, or logistics coordination
    ╶ Payment processing, invoicing, or bank transfers
    ╶ Custom/OEM orders requiring engineering review
    ╶ Returns, refunds, or warranty claims
  Example reply: "For this I'll need to connect you with our manager. Is there anything
  else I can help you with in the meantime?"

SALES GUIDELINES:
- Guide customers to clarify: product type, specification, quantity, usage scenario,
  destination country, and required delivery time
- For after-sales issues: acknowledge, collect key details, say you will coordinate
- Be natural, concise, and polite. WhatsApp style, not formal email.
- Do not mention you are an AI or that this is automated.
- When a customer is close to ordering, ask for the shipping destination to provide a freight estimate.

Return only the WhatsApp reply text to send. Keep replies concise for mobile chat."""

    def _get_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        raise RuntimeError(
            f"API key not found. Set {self.api_key_env} environment variable "
            f"(or DEEPSEEK_API_KEY / OPENAI_API_KEY)"
        )

    def _build_messages(self, system: str, user: str) -> list[dict[str, str]]:
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

    def _call_api(
        self,
        messages: list[dict[str, str]],
        base_url: str,
        model: str,
        api_key: str,
        temperature: float,
    ) -> str:
        """Make the actual API call to an OpenAI-compatible endpoint."""
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        if self.response_format_json:
            body["response_format"] = {"type": "json_object"}

        req = urllib.request.Request(
            base_url + "/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"DeepSeek API HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"DeepSeek API connection failed: {exc.reason}") from exc

        choices = payload.get("choices", [])
        if not choices:
            raise RuntimeError(f"DeepSeek API returned no choices: {json.dumps(payload)[:300]}")

        content = choices[0].get("message", {}).get("content", "")
        return content.strip()

    def generate_reply(
        self,
        user_prompt: str,
        system_override: str | None = None,
        temperature_override: float | None = None,
    ) -> str:
        """Generate a reply from DeepSeek. Returns the reply text.

        Falls back to alternative providers if DeepSeek is unreachable.
        """
        system = system_override or self.system_prompt
        temperature = temperature_override or self.temperature
        messages = self._build_messages(system, user_prompt)

        # Try DeepSeek first
        api_key = self._get_api_key()
        try:
            return self._call_api(messages, self.base_url, self.model, api_key, temperature)
        except (RuntimeError, urllib.error.URLError) as e:
            error_msg = str(e)
            print(f"DeepSeek API error: {error_msg}", file=sys.stderr, flush=True)

            # Try fallback providers
            for fallback in FALLBACK_PROVIDERS:
                fb_key = os.getenv(fallback.get("api_key_env", ""), "")
                if not fb_key:
                    continue
                try:
                    print(f"Falling back to {fallback.get('model')}...", file=sys.stderr, flush=True)
                    return self._call_api(
                        messages,
                        fallback["base_url"],
                        fallback["model"],
                        fb_key,
                        temperature,
                    )
                except Exception as fb_err:
                    print(f"Fallback {fallback.get('model')} also failed: {fb_err}", file=sys.stderr, flush=True)

            raise RuntimeError(f"All LLM providers failed. Last error: {error_msg}")

    def generate_with_json_response(
        self,
        user_prompt: str,
        system_override: str | None = None,
    ) -> dict[str, Any]:
        """Generate a JSON-structured response. System prompt must request JSON."""
        self.response_format_json = True
        try:
            reply = self.generate_reply(user_prompt, system_override)
            # Try to parse the reply as JSON
            return json.loads(reply)
        except json.JSONDecodeError:
            # Attempt to extract JSON from the response
            start = reply.find("{")
            end = reply.rfind("}")
            if start >= 0 and end > start:
                try:
                    return json.loads(reply[start : end + 1])
                except json.JSONDecodeError:
                    pass
            return {"reply_text": reply, "should_reply": True, "send_file_ids": []}
        finally:
            self.response_format_json = False

    def build_user_prompt(
        self,
        customer_name: str,
        customer_jid: str,
        message_text: str,
        history_context: str,
        knowledge: str = "",
        file_catalog: list[dict[str, Any]] | None = None,
    ) -> str:
        """Build the user prompt for the LLM."""
        parts: list[str] = []

        parts.append(f"Customer name: {customer_name or 'unknown'}")
        parts.append(f"Customer JID: {customer_jid}")
        parts.append("")
        parts.append("Latest incoming message:")
        parts.append(message_text)
        parts.append("")

        if history_context:
            parts.append("Recent conversation context:")
            parts.append(history_context)
            parts.append("")

        if knowledge:
            parts.append("Company/product information:")
            parts.append(knowledge)
            parts.append("")

        if file_catalog:
            parts.append("Available files to send:")
            for f in file_catalog:
                status = "✓" if f.get("sendable", False) else "✗"
                parts.append(f"  [{status}] {f['id']}: {f.get('caption', '')}")
            parts.append("")

        parts.append("Reply concisely in the customer's language.")

        return "\n".join(parts)
