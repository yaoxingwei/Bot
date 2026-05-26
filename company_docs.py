"""
Company documents management module.

Organizes all company files (product manuals, price lists, certificates, etc.)
in a structured directory under bot/company_docs/. Supports:

- File catalog with metadata (id, label, caption, path)
- Keyword-based file lookup
- LLM-enhanced file routing decision
- File validation (exists, size, type)
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DEFAULT_DOCS_DIR = Path(__file__).parent / "company_docs"


class CompanyDocs:
    """Manages company documents for the sales bot."""

    def __init__(self, docs_dir: str | Path = DEFAULT_DOCS_DIR):
        self.docs_dir = Path(docs_dir)
        self.docs_dir.mkdir(parents=True, exist_ok=True)

    # ── File catalog from config ─────────────────────────────────────

    def build_catalog(self, config_files: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Build a file catalog from config file entries."""
        catalog = []
        for item in config_files:
            path = Path(item["path"])
            if not path.is_absolute():
                path = self.docs_dir / path
            exists = path.exists()
            size = path.stat().st_size if exists else 0
            catalog.append({
                "id": item["id"],
                "label": item.get("label", item["id"]),
                "caption": item.get("caption", item.get("label", item["id"])),
                "path": str(path),
                "size": size,
                "sendable": exists,
                "mime": self._guess_mime(path),
            })
        return catalog

    def _guess_mime(self, path: Path) -> str:
        ext = path.suffix.lower()
        mime_map = {
            ".pdf": "application/pdf",
            ".doc": "application/msword",
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".xls": "application/vnd.ms-excel",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ".ppt": "application/vnd.ms-powerpoint",
            ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".txt": "text/plain",
            ".md": "text/markdown",
            ".csv": "text/csv",
        }
        return mime_map.get(ext, "application/octet-stream")

    def catalog_to_prompt(self, catalog: list[dict[str, Any]]) -> str:
        """Format catalog for LLM prompt inclusion."""
        if not catalog:
            return ""
        lines = ["Available company files to send to customers:"]
        for f in catalog:
            status = "✓ available" if f.get("sendable") else "✗ unavailable"
            lines.append(f"  - {f['id']}: {f['caption']} [{status}]")
        return "\n".join(lines)

    def get_by_id(self, catalog: list[dict[str, Any]], file_id: str) -> dict[str, Any] | None:
        """Find a file entry by ID."""
        for f in catalog:
            if f["id"] == file_id:
                return f
        return None

    def get_by_keyword(self, catalog: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
        """Simple keyword-based file matching."""
        matches = []
        text_lower = text.lower()
        for f in catalog:
            # Check if any label/caption keyword appears in the text
            for keyword in (f.get("label", ""), f.get("caption", ""), f.get("id", "")):
                for word in keyword.lower().replace("-", " ").replace("_", " ").split():
                    if len(word) > 2 and word in text_lower:
                        matches.append(f)
                        break
                else:
                    continue
                break
        return matches

    # ── Document scanning ───────────────────────────────────────────

    def scan_directory(self) -> list[dict[str, Any]]:
        """Scan the company_docs directory and return all files."""
        files = []
        for f in sorted(self.docs_dir.rglob("*")):
            if not f.is_file() or f.name.startswith("."):
                continue
            rel_path = f.relative_to(self.docs_dir)
            files.append({
                "id": str(rel_path),
                "label": f.stem.replace("-", " ").replace("_", " ").title(),
                "caption": f.name,
                "path": str(f),
                "size": f.stat().st_size,
                "sendable": True,
                "mime": self._guess_mime(f),
            })
        return files

    def list_directory_tree(self) -> str:
        """Return a human-readable directory tree of company docs."""
        lines = ["Company Documents:", "=" * 60]
        for f in sorted(self.docs_dir.rglob("*")):
            if not f.is_file() or f.name.startswith("."):
                continue
            rel = f.relative_to(self.docs_dir)
            size_kb = f.stat().st_size / 1024
            lines.append(f"  {rel}  ({size_kb:.1f} KB)")
        if len(lines) == 1:
            lines.append("  (empty - add files to bot/company_docs/)")
        return "\n".join(lines)


# ── Doc lookup for LLM-enhanced routing ────────────────────────────

def doc_routing_prompt(
    customer_text: str,
    history: str,
    catalog: list[dict[str, Any]],
) -> str:
    """Build a prompt for the LLM to decide which files to send.

    Returns a JSON-only prompt that the LLM can parse.
    """
    lines = [
        "Decide which files should be sent to the customer based on their message.",
        "Only choose files when the customer clearly asks for that material.",
        "Available files:",
    ]
    for f in catalog:
        lines.append(f"  - id: {f['id']}, caption: {f['caption']}")
    lines.extend([
        "",
        "Latest customer message:",
        customer_text,
    ])
    if history:
        lines.extend(["", "Conversation context:", history])

    lines.extend([
        "",
        'Return JSON: {"send": ["file-id1", "file-id2"]} or {"send": []}',
        "Only include IDs from the available files list above.",
    ])
    return "\n".join(lines)
