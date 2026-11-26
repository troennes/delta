"""Describing the difference between two text snapshots."""

from __future__ import annotations

import difflib
from dataclasses import dataclass

SMALL_MAX_LINES = 3
SMALL_MAX_CHARS = 300
MAX_DIFF_LINES = 400


@dataclass
class Change:
    small: bool
    old: str
    new: str
    diff_lines: list[str]  # unified diff without file headers; empty for small changes
    added: int
    removed: int
    truncated: bool = False


def is_small(old: str, new: str) -> bool:
    return all(
        len(t.splitlines()) <= SMALL_MAX_LINES and len(t) <= SMALL_MAX_CHARS for t in (old, new)
    )


def has_new_lines(old: str, new: str) -> bool:
    """True if the new text has a line not present anywhere in the old text.

    Edited lines count; lines that were only removed or moved do not.
    """
    old_lines = set(old.splitlines())
    return any(line not in old_lines for line in new.splitlines())


def compute_change(old: str, new: str, context: int = 2) -> Change:
    old_lines, new_lines = old.splitlines(), new.splitlines()
    diff = list(difflib.unified_diff(old_lines, new_lines, lineterm="", n=context))[2:]  # drop ---/+++ headers
    added = sum(1 for l in diff if l.startswith("+"))
    removed = sum(1 for l in diff if l.startswith("-"))
    truncated = len(diff) > MAX_DIFF_LINES
    if truncated:
        diff = diff[:MAX_DIFF_LINES]
    small = is_small(old, new)
    return Change(small=small, old=old, new=new, diff_lines=[] if small else diff,
                  added=added, removed=removed, truncated=truncated)


def render_text(change: Change) -> str:
    if change.small:
        if "\n" not in change.old + change.new:
            return f"Old: {change.old}\nNew: {change.new}"
        return f"Old:\n{_indent(change.old)}\n\nNew:\n{_indent(change.new)}"
    out = [f"{change.added} line(s) added, {change.removed} line(s) removed:", ""]
    out.extend(change.diff_lines)
    if change.truncated:
        out.append(f"... diff truncated at {MAX_DIFF_LINES} lines")
    return "\n".join(out)


def _indent(text: str) -> str:
    return "\n".join("    " + line for line in text.splitlines())
