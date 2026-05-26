"""
Chat history compression module.

When a customer's conversation exceeds the configured threshold (default 4000 chars),
this module summarizes old messages using the LLM and replaces them with a compact
summary in the CRM database.

Strategy:
1. Detect customers with > threshold chars of uncompressed history
2. Take the oldest messages (up to 80% of the total)
3. Ask LLM to summarize into a concise business summary
4. Mark old messages as compressed, store the summary
5. Keep only recent 20% of messages + the summary for context
"""

from __future__ import annotations

import json
import sys
import time
from typing import Any

from llm_client import LLMClient


def build_compression_prompt(messages: list[dict[str, Any]]) -> str:
    """Build a prompt to summarize a batch of chat messages."""
    lines = [
        "You are compressing a WhatsApp sales conversation for CRM record-keeping.",
        "Extract and preserve the following information in a concise summary:",
        "",
        "1. Products discussed (names, models, quantities, prices mentioned)",
        "2. Customer preferences and requirements",
        "3. Quotes given and payment terms discussed",
        "4. Orders placed and order details",
        "5. Delivery/logistics information mentioned",
        "6. Any after-sales issues or complaints",
        "7. Key decisions made and next steps agreed",
        "8. Important dates, deadlines, or follow-up commitments",
        "",
        "Format the summary as bullet points. Keep it under 800 characters.",
        "If no business-relevant information is found, write '(no business content)'",
        "",
        "Messages to compress (oldest first):",
    ]

    for msg in messages:
        who = "Customer" if not msg.get("from_me") else "Agent"
        text = msg.get("text", "") or ""
        lines.append(f"  [{who}] {text[:300]}")

    lines.append("")
    lines.append("Summary:")
    return "\n".join(lines)


def compress_conversation(
    llm: LLMClient,
    messages: list[dict[str, Any]],
    customer_name: str,
) -> str:
    """Compress a list of messages into a summary using the LLM.

    Returns the summary text. If compression fails or messages are empty,
    returns a fallback message.
    """
    if not messages:
        return "(no messages to compress)"

    prompt = build_compression_prompt(messages)

    system = (
        "You are a CRM data entry specialist. Compress sales conversations "
        "into concise business summaries. Preserve all commercially relevant details. "
        "Output plain text only, no markdown."
    )

    try:
        summary = llm.generate_reply(prompt, system_override=system, temperature_override=0.1)
        return summary[:800]  # Hard cap at 800 chars
    except Exception as e:
        print(f"Compression failed for {customer_name}: {e}", file=sys.stderr, flush=True)
        return f"(compression failed: {len(messages)} messages archived)"


def get_messages_for_compression(
    messages: list[dict[str, Any]],
    keep_recent_pct: float = 0.2,
    min_messages: int = 10,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split messages into 'to compress' and 'keep' batches.

    Returns (old_messages_to_compress, recent_messages_to_keep).
    """
    if len(messages) < min_messages:
        return [], messages

    keep_count = max(int(len(messages) * keep_recent_pct), min_messages // 2)
    split_point = len(messages) - keep_count

    old_msgs = messages[:split_point]
    recent_msgs = messages[split_point:]

    return old_msgs, recent_msgs
