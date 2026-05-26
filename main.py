#!/usr/bin/env python3.11
"""
Sales Bot — WhatsApp Sales Assistant with CRM, DeepSeek AI, and Customer Management.

Architecture:
  - Uses wacli binary for WhatsApp transport (auth, send, receive)
  - DeepSeek API for LLM-powered replies
  - SQLite-backed CRM with star ratings, tags, conversation history
  - Auto-compression of long conversations
  - Auto-greeting for stale customers
  - Company documents management
  - Exportable reports

Usage:
  python bot/main.py --config bot/config.json
  python bot/main.py --config bot/config.json --export-csv /tmp/
  python bot/main.py --config bot/config.json --customer-detail <jid>
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

# Make sure we can import sibling modules
_BOT_DIR = Path(__file__).parent
if str(_BOT_DIR) not in sys.path:
    sys.path.insert(0, str(_BOT_DIR))

from crm import CRMDB, compute_star_rating, detect_tags_from_message
from llm_client import LLMClient
from wacli_client import WacliClient
from company_docs import CompanyDocs, doc_routing_prompt
from history_compressor import compress_conversation, get_messages_for_compression
from report import (
    export_customers_csv,
    export_customers_markdown,
    show_customer_detail,
)

# ── Constants ───────────────────────────────────────────────────────

VERSION = "1.0.0"

# Default config values
DEFAULT_CONFIG = {
    "wacli_bin": "./dist/wacli",
    "store_dir": "",
    "state_dir": "bot/state",
    "data_dir": "bot/data",
    "docs_dir": "bot/company_docs",
    "export_dir": "bot/exports",
    "knowledge_file": "",
    "knowledge_max_chars": 12000,
    "context_max_chars": 12000,
    "inbound_scan_limit": 20,
    "sync_before_poll": True,
    "max_history_chars": 4000,  # Compression threshold
    "greeting_inactive_days": 7,  # Auto-greeting threshold
    "greeting_interval_hours": 24,  # Don't greet same customer more than once per N hours
    "max_history_for_llm": 30,  # Messages to pass to LLM for context
    "model": {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "api_key_env": "DEEPSEEK_API_KEY",
        "temperature": 0.3,
        "response_format_json": False,
        "force_ipv4": False,
        "timeout_seconds": 60,
    },
    "polling": {
        "hot_seconds": 5,
        "hot_window_seconds": 300,
        "cold_start_seconds": 20,
        "cold_max_seconds": 180,
    },
    "file_retry": {
        "max_attempts": 12,
        "base_delay_seconds": 60,
        "max_delay_seconds": 3600,
    },
    "files": [],
    "owners": [],
    "system_prompt": "",
    "greeting_message": "",
    "bot_name": "Sales Bot",
}

# ── Helpers ─────────────────────────────────────────────────────────


def load_config(path: str) -> dict[str, Any]:
    """Load and merge config with defaults."""
    config_path = Path(path)
    if not config_path.exists():
        print(f"Config file not found: {path}, using defaults", file=sys.stderr, flush=True)
        return dict(DEFAULT_CONFIG)

    with config_path.open("r", encoding="utf-8") as f:
        user_config = json.load(f)

    # Deep merge
    merged = dict(DEFAULT_CONFIG)
    merged.update(user_config)
    return merged


def load_state(state_dir: str) -> dict[str, Any]:
    """Load persistent bot state."""
    path = Path(state_dir) / "bot_state.json"
    if path.exists():
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    return {"enabled": True, "processed": {}, "greeted": {}, "started_at": int(time.time())}


def save_state(state_dir: str, state: dict[str, Any]) -> None:
    """Save persistent bot state."""
    path = Path(state_dir) / "bot_state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    tmp.replace(path)


def is_owner(owners: list[str], chat: str, sender: str) -> bool:
    """Check if a message sender is a bot owner."""
    candidates = {chat, sender}
    for o in owners:
        if o in candidates:
            return True
    return False



def build_greeting_message(config: dict[str, Any], customer: dict[str, Any]) -> str:
    """Build an auto-greeting message for a stale customer."""
    custom = config.get("greeting_message", "")
    if custom:
        name = customer.get("name", "") or customer.get("phone", "") or "there"
        return custom.replace("{name}", name)

    name = customer.get("name", "") or customer.get("phone", "") or ""
    days = (int(time.time()) - customer.get("last_contact_ts", 0)) // 86400

    if name:
        return (
            f"Hi {name}, long time no see! It's been {days} days since we last talked. "
            f"Just checking in — any new requirements or projects I can help with?"
        )
    else:
        return (
            f"Hi there! It's been {days} days since we last talked. "
            f"Just checking in — any new requirements or projects I can help with?"
        )


def build_llm_context(
    crm: CRMDB,
    wacli: WacliClient,
    chat: str,
    max_msgs: int = 30,
) -> str:
    """Build compressed context for the LLM from both CRM and wacli sources."""
    # Get from CRM first (more structured)
    crm_msgs = crm.get_conversation(chat, limit=max_msgs)
    if crm_msgs:
        lines = ["Recent conversation:"]
        for m in crm_msgs:
            who = "Agent" if m.get("from_me") else "Customer"
            text = (m.get("text", "") or "")[:300]
            if text:
                lines.append(f"  [{who}] {text}")
        return "\n".join(lines)

    # Fallback: get from wacli
    wacli_msgs = wacli.list_messages(chat=chat, limit=max_msgs, asc=True)
    if wacli_msgs:
        lines = ["Recent conversation:"]
        for m in wacli_msgs:
            from_me = m.get("FromMe", False)
            who = "Agent" if from_me else "Customer"
            text = wacli.get_text(m)[:300]
            if text:
                lines.append(f"  [{who}] {text}")
        return "\n".join(lines)

    return "(no previous conversation context)"


# ── Control Command Handler ──────────────────────────────────────────


def handle_control_command(
    config: dict[str, Any],
    state: dict[str, Any],
    chat: str,
    sender: str,
    text: str,
    crm: CRMDB,
    wacli: WacliClient,
) -> str | None:
    """Handle /commands from bot owners. Returns reply text or None."""
    if not text.startswith("/"):
        return None

    owners = config.get("owners", [])
    if not is_owner(owners, chat, sender):
        return ""  # Silently ignore unauthorized commands

    cmd = text.strip().lower().split()[0]

    if cmd == "/help":
        return (
            "Bot commands:\n"
            "/help - This help\n"
            "/status - Show bot status\n"
            "/start - Enable auto-reply\n"
            "/stop - Disable auto-reply\n"
            "/report - Export customer report\n"
            "/customers - Show customer summary\n"
            "/customer <jid|phone|name> - Show customer detail\n"
            "/export - Export all data to CSV\n"
            "/docs - List company documents\n"
            "/greet - Trigger stale customer greeting\n"
            "/compress - Force history compression\n"
            "/star <jid> <1-5> - Set customer star rating\n"
            "/note <jid> <text> - Add note to customer\n"
            "/tag <jid> <add|remove> <tag> - Manage tags"
        )

    if cmd == "/status":
        enabled = state.get("enabled", True)
        processed = len(state.get("processed", {}))
        total_customers = len(crm.get_all_customers())
        uptime = int(time.time()) - state.get("started_at", int(time.time()))
        hours = uptime // 3600
        mins = (uptime % 3600) // 60
        return (
            f"Bot Status:\n"
            f"  State: {'🟢 Running' if enabled else '🔴 Paused'}\n"
            f"  Customers: {total_customers}\n"
            f"  Messages Processed: {processed}\n"
            f"  Uptime: {hours}h {mins}m"
        )

    if cmd == "/start":
        state["enabled"] = True
        return "✅ Bot resumed."

    if cmd == "/stop":
        state["enabled"] = False
        return "⏸️ Bot paused."

    if cmd == "/report":
        export_path = export_customers_markdown(crm, config.get("export_dir", "bot/exports"))
        csv_path = export_customers_csv(crm, config.get("export_dir", "bot/exports"))
        return f"📊 Reports generated:\n  Markdown: {export_path}\n  CSV: {csv_path}"

    if cmd == "/customers":
        return crm.export_summary()

    if cmd == "/customer":
        query = text[len(cmd):].strip()
        if not query:
            return "Usage: /customer <jid|phone|name>"

        # Search
        results = crm.search_customers(query)
        if not results:
            return f"Customer not found: {query}"
        if len(results) > 1:
            lines = ["Multiple customers found:"]
            for c in results:
                name = c.get("name") or c.get("phone") or c.get("jid", "")[:20]
                stars = "★" * c.get("star_rating", 0)
                lines.append(f"  {name} — {stars} — {c.get('jid', '')}")
            return "\n".join(lines)

        detail = show_customer_detail(crm, results[0]["jid"])
        return detail or "Customer not found."

    if cmd == "/export":
        csv_path = export_customers_csv(crm, config.get("export_dir", "bot/exports"))
        md_path = export_customers_markdown(crm, config.get("export_dir", "bot/exports"))
        return f"✅ Exported:\n  CSV: {csv_path}\n  Markdown: {md_path}"

    if cmd == "/docs":
        docs = CompanyDocs(config.get("docs_dir", "bot/company_docs"))
        return docs.list_directory_tree()

    if cmd == "/greet":
        state["greeted"] = {}
        return "🔄 Stale customer greeting state reset. Will greet on next poll."

    if cmd == "/compress":
        return force_compress_all(crm, config, state)

    if cmd == "/star":
        parts = text[len(cmd):].strip().split(None, 1)
        if len(parts) != 2:
            return "Usage: /star <jid> <1-5>"
        try:
            rating = int(parts[1])
            crm.update_customer_rating(parts[0], rating)
            return f"✅ Customer {parts[0][:20]} rated {rating}★"
        except ValueError:
            return "Invalid rating. Use 1-5."

    if cmd == "/note":
        parts = text[len(cmd):].strip().split(None, 1)
        if len(parts) != 2:
            return "Usage: /note <jid> <note text>"
        crm.update_customer_notes(parts[0], parts[1])
        return f"✅ Note added to {parts[0][:20]}"

    if cmd == "/tag":
        parts = text[len(cmd):].strip().split(None, 2)
        if len(parts) != 3:
            return "Usage: /tag <jid> <add|remove> <tag>"
        action, tag = parts[1], parts[2]
        if action == "add":
            crm.add_tag(parts[0], tag)
            return f"✅ Tag '{tag}' added"
        elif action == "remove":
            crm.remove_tag(parts[0], tag)
            return f"✅ Tag '{tag}' removed"
        return "Action must be 'add' or 'remove'"

    return None  # Unknown command, let LLM handle


def force_compress_all(crm: CRMDB, config: dict[str, Any], state: dict[str, Any]) -> str:
    """Force compression for all customers exceeding threshold."""
    max_chars = config.get("max_history_chars", 16000)
    customers = crm.get_customers_needing_compression(max_chars=max_chars, limit=20)

    if not customers:
        return "✅ No customers need compression."

    llm = LLMClient(config)

    compressed = 0
    failed = 0
    for customer in customers:
        jid = customer["jid"]
        name = customer.get("name", jid[:15])
        msgs = crm.get_conversation(jid, limit=500)
        if len(msgs) < 10:
            continue

        old_msgs, keep_msgs = get_messages_for_compression(msgs, keep_recent_pct=0.2)
        if not old_msgs:
            continue

        summary = compress_conversation(llm, old_msgs, name)
        original_chars = sum(len(m.get("text", "") or "") for m in old_msgs)
        crm.mark_compressed(jid, summary, original_chars)
        compressed += 1

    msg = f"✅ Compression complete: {compressed} conversations compressed"
    if failed:
        msg += f", {failed} failed"
    return msg


# ── Main Bot Loop ──────────────────────────────────────────────────


class SalesBot:
    """WhatsApp Sales Bot with full CRM, DeepSeek AI, and document management."""

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.state_dir = config.get("state_dir", "bot/state")
        self.data_dir = config.get("data_dir", "bot/data")

        # Initialize components
        wacli_bin = config.get("wacli_bin", "./dist/wacli")
        store_dir = config.get("store_dir", "")
        self.wacli = WacliClient(wacli_bin, store_dir=store_dir)
        self.crm = CRMDB(self.data_dir)
        self.llm = LLMClient(config)
        self.docs = CompanyDocs(config.get("docs_dir", "bot/company_docs"))

        # Build file catalog
        self.file_catalog = self.docs.build_catalog(config.get("files", []))
        self.docs_by_id = {f["id"]: f for f in self.file_catalog}

        # State
        self.state = {}
        self._load_state()

        # Greeting tracker
        self._greeting_inactive_days = config.get("greeting_inactive_days", 7)
        self._greeting_interval_hours = config.get("greeting_interval_hours", 24)

        # Background compression
        self._compression_stop = threading.Event()
        self._compression_thread: threading.Thread | None = None
        self._compression_interval = 300  # check every 5 minutes

    def _load_state(self) -> None:
        self.state = load_state(self.state_dir)

    def _save_state(self) -> None:
        save_state(self.state_dir, self.state)

    def _get_processed_key(self, chat: str, msg_id: str) -> str:
        return f"{chat}:{msg_id}"

    def _is_processed(self, chat: str, msg_id: str) -> bool:
        key = self._get_processed_key(chat, msg_id)
        return key in self.state.get("processed", {})

    def _mark_processed(self, chat: str, msg_id: str) -> None:
        key = self._get_processed_key(chat, msg_id)
        self.state.setdefault("processed", {})[key] = int(time.time())

    def _should_greet(self, customer: dict[str, Any]) -> bool:
        """Check if we should send an auto-greeting to this customer."""
        now = int(time.time())
        last_contact = customer.get("last_contact_ts", 0)
        last_greeting = customer.get("last_greeting_ts", 0)
        days_since = (now - last_contact) // 86400
        hours_since_greeting = (now - last_greeting) // 3600 if last_greeting else float("inf")

        return (
            days_since >= self._greeting_inactive_days
            and hours_since_greeting >= self._greeting_interval_hours
        )

    def _send_text(self, chat: str, text: str, dry_run: bool = False) -> None:
        """Send a text message."""
        if dry_run:
            print(f"[DRY RUN] Would send to {chat}: {text[:80]}...", flush=True)
            return
        try:
            result = self.wacli.send_text(chat, text)
            print(f"Sent to {chat}: {result}", flush=True)
        except Exception as e:
            print(f"Send failed to {chat}: {e}", file=sys.stderr, flush=True)

    def _send_file(self, chat: str, file_path: str, caption: str = "") -> None:
        """Send a file."""
        try:
            result = self.wacli.send_file(chat, file_path, caption)
            print(f"File sent to {chat}: {result}", flush=True)
        except Exception as e:
            print(f"File send failed to {chat}: {e}", file=sys.stderr, flush=True)

    def process_message(
        self,
        msg: dict[str, Any],
        dry_run: bool = False,
    ) -> bool:
        """Process a single incoming message. Returns True if handled."""
        chat = self.wacli.get_chat_jid(msg)
        msg_id = self.wacli.get_msg_id(msg)
        text = self.wacli.get_text(msg)
        from_me = msg.get("FromMe", False)
        sender = str(msg.get("SenderJID", ""))
        push_name = str(msg.get("PushName", msg.get("sender_name", "")))

        # Skip own messages, empty, or already processed
        if from_me or not chat or not msg_id or not text:
            return False
        if self._is_processed(chat, msg_id):
            return False

        print(f"Processing: chat={chat} id={msg_id} text={text[:80]}", flush=True)

        # ── Step 1: Update CRM ──
        customer = self.crm.update_customer_after_message(
            jid=chat,
            text=text,
            from_me=False,
            name=push_name,
        )
        self.crm.add_message(
            jid=chat,
            msg_id=msg_id,
            text=text,
            from_me=False,
        )

        # ── Step 2: Check control commands ──
        reply = handle_control_command(
            self.config, self.state, chat, sender, text, self.crm, self.wacli,
        )
        if reply is not None:
            if reply:
                self.crm.add_message(
                    jid=chat,
                    msg_id=f"reply_{int(time.time())}",
                    text=reply,
                    from_me=True,
                )
                self._send_text(chat, reply, dry_run)
            self._mark_processed(chat, msg_id)
            self._save_state()
            return True

        # ── Step 3: Check if bot is enabled ──
        if not self.state.get("enabled", True):
            self._mark_processed(chat, msg_id)
            self._save_state()
            return True

        # ── Step 4: Build LLM context ──
        context = build_llm_context(
            self.crm, self.wacli, chat,
            max_msgs=self.config.get("max_history_for_llm", 30),
        )

        # Knowledge base
        knowledge = ""
        kb_file = self.config.get("knowledge_file", "")
        if kb_file:
            try:
                kb_path = Path(kb_file)
                if kb_path.exists():
                    knowledge = kb_path.read_text(encoding="utf-8")[:self.config.get("knowledge_max_chars", 12000)]
            except Exception as e:
                print(f"Knowledge read failed: {e}", file=sys.stderr, flush=True)

        # ── Step 5: Generate LLM reply ──
        user_prompt = self.llm.build_user_prompt(
            customer_name=customer.get("name", "") or push_name,
            customer_jid=chat,
            message_text=text,
            history_context=context,
            knowledge=knowledge,
            file_catalog=self.file_catalog,
        )

        try:
            reply_text = self.llm.generate_reply(user_prompt)
        except Exception as e:
            print(f"LLM reply failed: {e}", file=sys.stderr, flush=True)
            reply_text = ""

        if reply_text:
            self.crm.add_message(
                jid=chat,
                msg_id=f"bot_{int(time.time())}",
                text=reply_text,
                from_me=True,
            )
            self._send_text(chat, reply_text, dry_run)

        # ── Step 6: LLM file routing ──
        if self.file_catalog and self.config.get("llm_file_routing", False) and reply_text:
            routing_prompt = doc_routing_prompt(text, context, self.file_catalog)
            try:
                decision = self.llm.generate_with_json_response(routing_prompt)
                file_ids = decision.get("send", [])
                for fid in file_ids:
                    item = self.docs_by_id.get(fid)
                    if item and item.get("sendable"):
                        self._send_file(chat, item["path"], item.get("caption", ""))
            except Exception as e:
                print(f"File routing failed: {e}", file=sys.stderr, flush=True)

        self._mark_processed(chat, msg_id)
        self._save_state()
        return True

    def check_greetings(self, dry_run: bool = False) -> int:
        """Check for stale customers and send auto-greetings."""
        now = int(time.time())
        customers = self.crm.get_stale_customers(
            days=self._greeting_inactive_days,
            limit=20,
        )

        greeted = 0
        for customer in customers:
            jid = customer["jid"]
            if not self._should_greet(customer):
                continue

            msg = build_greeting_message(self.config, customer)
            print(f"Greeting stale customer: {jid}", flush=True)
            self._send_text(jid, msg, dry_run)
            greeted += 1

        return greeted

    def _compression_worker(self) -> None:
        """Background thread: periodically compress long conversations."""
        print("[compression] Worker started", flush=True)
        while not self._compression_stop.is_set():
            self._compression_stop.wait(timeout=self._compression_interval)
            if self._compression_stop.is_set():
                break
            try:
                max_chars = self.config.get("max_history_chars", 16000)
                customers = self.crm.get_customers_needing_compression(max_chars=max_chars, limit=5)
                for customer in customers:
                    if self._compression_stop.is_set():
                        break
                    jid = customer["jid"]
                    name = customer.get("name", jid[:15])
                    msgs = self.crm.get_conversation(
                        jid, limit=max_chars // 80 + 200
                    )
                    if len(msgs) < 10:
                        continue
                    old_msgs, keep_msgs = get_messages_for_compression(msgs, keep_recent_pct=0.25)
                    if not old_msgs:
                        continue
                    print(f"[compression] Compressing {len(old_msgs)} msgs for {name}", flush=True)
                    summary = compress_conversation(self.llm, old_msgs, name)
                    original_chars = sum(len(m.get("text", "") or "") for m in old_msgs)
                    self.crm.mark_compressed(jid, summary, original_chars)
                    print(f"[compression] {name}: {original_chars} chars → {len(summary)} chars", flush=True)
            except Exception as e:
                print(f"[compression] Error: {e}", file=sys.stderr, flush=True)

    def _start_compression_worker(self) -> None:
        """Start background compression thread."""
        self._compression_thread = threading.Thread(
            target=self._compression_worker,
            daemon=True,
            name="compression-worker",
        )
        self._compression_thread.start()

    def _stop_compression_worker(self) -> None:
        """Signal and join background compression thread."""
        self._compression_stop.set()
        if self._compression_thread and self._compression_thread.is_alive():
            self._compression_thread.join(timeout=30)

    def poll_once(self, dry_run: bool = False) -> int:
        """Single poll cycle: sync, fetch messages, process."""
        handled = 0

        # ── Sync ──
        if self.config.get("sync_before_poll", True):
            try:
                self.wacli.sync_once(timeout=90)
            except Exception as e:
                print(f"Sync failed: {e}", file=sys.stderr, flush=True)

        # ── Fetch inbound messages ──
        try:
            messages = self.wacli.list_messages(
                limit=self.config.get("inbound_scan_limit", 20),
                from_them_only=True,
            )
        except Exception as e:
            print(f"Message fetch failed: {e}", file=sys.stderr, flush=True)
            return 0

        if not messages:
            messages = []

        # Process in chronological order
        for msg in reversed(messages):
            try:
                if self.process_message(msg, dry_run):
                    handled += 1
            except Exception as e:
                print(f"Message processing error: {e}", file=sys.stderr, flush=True)
                traceback.print_exc()

        # ── Auto-greeting ──
        if handled == 0 and self.state.get("enabled", True):
            try:
                greeted = self.check_greetings(dry_run)
                if greeted:
                    handled += greeted
            except Exception as e:
                print(f"Greeting check failed: {e}", file=sys.stderr, flush=True)

        return handled

    def run_forever(self) -> None:
        """Main loop: poll, sleep, repeat."""
        polling = self.config.get("polling", {})
        hot = float(polling.get("hot_seconds", 5))
        cold_start = float(polling.get("cold_start_seconds", 20))
        cold_max = float(polling.get("cold_max_seconds", 180))
        hot_window = float(polling.get("hot_window_seconds", 300))

        sleep_s = cold_start
        last_activity = time.time()

        print(f"Sales Bot v{VERSION} started.", flush=True)
        print(f"  Model: {self.config.get('model', {}).get('model', 'deepseek-chat')}", flush=True)
        print(f"  CRM data: {self.crm.db_path}", flush=True)
        print(f"  State dir: {self.state_dir}", flush=True)
        print(f"  Polling: hot={hot}s cold=({cold_start}s→{cold_max}s)", flush=True)
        print("Press Ctrl+C to stop.", flush=True)

        self._start_compression_worker()

        while True:
            try:
                handled = self.poll_once()
                self._save_state()

                now = time.time()
                if handled:
                    last_activity = now
                    sleep_s = hot
                elif now - last_activity < hot_window:
                    sleep_s = hot
                else:
                    sleep_s = min(cold_max, max(cold_start, sleep_s * 1.5))

                print(f"Poll: handled={handled} next_sleep={sleep_s:.1f}s", flush=True)
                time.sleep(sleep_s)

            except KeyboardInterrupt:
                print("\nShutting down...", flush=True)
                self._stop_compression_worker()
                self._save_state()
                self.crm.close()
                sys.exit(0)

            except Exception as e:
                print(f"Bot error: {e}", file=sys.stderr, flush=True)
                traceback.print_exc()
                self._save_state()
                time.sleep(min(cold_max, max(cold_start, sleep_s)))


# ── CLI Entry Point ────────────────────────────────────────────────


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Sales Bot — WhatsApp Sales Assistant with CRM and DeepSeek AI",
    )
    parser.add_argument(
        "--config", "-c",
        default="bot/config.json",
        help="Path to config file (default: bot/config.json)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Print actions without actually sending messages",
    )
    parser.add_argument(
        "--export-csv", metavar="DIR",
        help="Export customers to CSV and exit",
    )
    parser.add_argument(
        "--export-md", metavar="DIR",
        help="Export customers to Markdown and exit",
    )
    parser.add_argument(
        "--customer-detail", metavar="JID",
        help="Show customer detail and exit",
    )
    parser.add_argument(
        "--summary", action="store_true",
        help="Show customer summary table and exit",
    )
    parser.add_argument(
        "--version", action="store_true",
        help="Show version",
    )

    args = parser.parse_args()

    if args.version:
        print(f"Sales Bot v{VERSION}")
        return 0

    config = load_config(args.config)

    # Initialize CRM
    data_dir = config.get("data_dir", "bot/data")
    crm = CRMDB(data_dir)

    # One-shot commands
    if args.export_csv:
        path = export_customers_csv(crm, args.export_csv)
        print(f"Exported: {path}")
        return 0

    if args.export_md:
        path = export_customers_markdown(crm, args.export_md)
        print(f"Exported: {path}")
        return 0

    if args.customer_detail:
        detail = show_customer_detail(crm, args.customer_detail)
        if detail:
            print(detail)
        else:
            print(f"Customer not found: {args.customer_detail}")
            return 1
        return 0

    if args.summary:
        print(crm.export_summary())
        return 0

    # Run bot
    bot = SalesBot(config)
    if args.dry_run:
        bot.poll_once(dry_run=True)
    else:
        bot.run_forever()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
