"""
WhatsApp transport layer — wraps the wacli binary for all WhatsApp operations.

All WhatsApp I/O goes through this module. The binary is configured in
config.json (key: "wacli_bin"). Defaults to "../dist/wacli" relative to bot/.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def run_cmd(cmd: list[str], timeout: int | None = None) -> subprocess.CompletedProcess[str]:
    """Run a shell command and return the result."""
    return subprocess.run(cmd, text=True, capture_output=True, timeout=timeout)


def run_json(cmd: list[str], timeout: int | None = None) -> dict[str, Any]:
    """Run a command that returns JSON on stdout."""
    proc = run_cmd(cmd, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command {' '.join(cmd[:3])}... failed (exit={proc.returncode}): "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    if not proc.stdout.strip():
        return {}
    return json.loads(proc.stdout)


class WacliClient:
    """Thin wrapper around the wacli CLI binary."""

    def __init__(self, wacli_bin: str, store_dir: str | None = None, lock_wait: str = "30s"):
        self.bin = wacli_bin
        self._base: list[str] = [wacli_bin]
        if store_dir:
            self._base.extend(["--store-dir", store_dir])
        self._base.extend(["--lock-wait", lock_wait])

    def _args(self, *extra: str) -> list[str]:
        return self._base + list(extra)

    # ── Auth ──────────────────────────────────────────────────────────

    def ensure_authed(self, timeout: int = 60) -> bool:
        """Quick auth check: run 'doctor' and return True if connected."""
        proc = run_cmd(self._args("doctor"), timeout=timeout)
        return proc.returncode == 0

    def login_qr(self, timeout: int = 120) -> bool:
        """Run QR auth. openclaw/wacli uses 'auth' instead of 'login qr'."""
        print("Scan the QR code to log in to WhatsApp...", flush=True)
        proc = run_cmd(self._args("--timeout", "120s", "auth"), timeout=timeout)
        return proc.returncode == 0

    # ── Sync ──────────────────────────────────────────────────────────

    def sync_once(self, timeout: int = 90, idle_exit: str = "3s") -> bool:
        """Run a one-shot sync with idle exit."""
        proc = run_cmd(
            self._args("--timeout", "45s", "sync", "--once", "--idle-exit", idle_exit),
            timeout=timeout,
        )
        return proc.returncode == 0

    # ── Messages ──────────────────────────────────────────────────────

    def list_messages(
        self,
        chat: str | None = None,
        limit: int = 50,
        asc: bool = False,
        from_them_only: bool = False,
    ) -> list[dict[str, Any]]:
        """List messages, optionally filtered by chat."""
        args = ["--json", "messages", "list", "--limit", str(limit)]
        if asc:
            args.append("--asc")
        if chat:
            args.extend(["--chat", chat])
        if from_them_only:
            args.append("--from-them")
        data = run_json(self._args(*args), timeout=60)
        # wacli wraps results under "data" then "messages"
        msgs = data
        for key in ("data", "messages"):
            if isinstance(msgs, dict):
                msgs = msgs.get(key, msgs)
        if isinstance(msgs, dict):
            msgs = msgs.get("messages", [])
        if not isinstance(msgs, list):
            return []
        return msgs

    def list_chats(self, limit: int = 100) -> list[dict[str, Any]]:
        """List all recent chats."""
        proc = run_cmd(self._args("--json", "chats", "--limit", str(limit)), timeout=60)
        if proc.returncode != 0:
            return []
        data = json.loads(proc.stdout)
        return data.get("chats", data.get("data", []))

    # ── Send ──────────────────────────────────────────────────────────

    def send_text(self, to: str, text: str, timeout: int = 300) -> str:
        """Send a text message. Returns message ID."""
        proc = run_cmd(
            self._args(
                "--timeout", "5m",
                "send", "text", "--to", to, "--message", text,
            ),
            timeout=timeout + 30,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or proc.stdout.strip())
        # Output: "Sent to <jid> (id <msg_id>)"
        out = proc.stdout.strip()
        return out

    def send_file(
        self, to: str, file_path: str, caption: str = "",
        timeout: int = 900,
    ) -> str:
        """Send a file. Returns message ID."""
        cmd = self._args(
            "--timeout", "15m",
            "send", "file", "--to", to, "--file", file_path,
        )
        if caption:
            cmd.extend(["--caption", caption])
        proc = run_cmd(cmd, timeout=timeout + 30)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or proc.stdout.strip())
        return proc.stdout.strip()

    # ── Presence ──────────────────────────────────────────────────────

    def send_presence(self, chat: str, presence: str = "typing") -> None:
        """Set chat presence. openclaw/wacli: 'presence typing --to <chat>'."""
        proc = run_cmd(
            self._args("--timeout", "10s", "presence", presence, "--to", chat),
            timeout=15,
        )
        if proc.returncode != 0:
            print(f"presence set failed: {proc.stderr.strip()}", file=sys.stderr, flush=True)

    # ── Contact helpers ───────────────────────────────────────────────

    def msg_field(self, msg: dict[str, Any], *names: str) -> str:
        """Extract a field from a message dict, trying multiple key names."""
        for name in names:
            value = msg.get(name)
            if value is not None:
                return str(value)
        return ""

    def get_chat_jid(self, msg: dict[str, Any]) -> str:
        return self.msg_field(msg, "ChatJID", "chat_jid", "chat")

    def get_msg_id(self, msg: dict[str, Any]) -> str:
        return self.msg_field(msg, "MsgID", "msg_id", "id", "ID")

    def get_text(self, msg: dict[str, Any]) -> str:
        return self.msg_field(msg, "Text", "text", "DisplayText", "display_text").strip()
