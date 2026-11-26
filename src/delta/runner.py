"""One monitoring pass: check every due target, detect changes, notify."""

from __future__ import annotations

import fcntl
import logging
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .config import Config, Target, format_interval
from .diffing import compute_change, has_new_lines
from .extract import ExtractError, extract_text
from .fetch import FetchError, FetchResult, fetch
from .logsetup import target_context
from .notify import Mailer, NotifyError, change_message, failure_message, recovery_message
from .store import Store, TargetState, content_hash, utcnow

log = logging.getLogger(__name__)

Fetcher = Callable[[Target, str], FetchResult]


class AlreadyRunning(Exception):
    pass


@dataclass
class RunSummary:
    checked: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    suppressed: list[str] = field(default_factory=list)  # changed, but no email because of notify_on
    baseline: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    notify_errors: list[str] = field(default_factory=list)


def slack(interval: int) -> timedelta:
    """Tolerance so a target with every=30m is not skipped because cron fired a second early."""
    return timedelta(seconds=min(60, interval * 0.1))


def next_due(target: Target, state: TargetState) -> datetime | None:
    if state.last_check is None:
        return None
    return state.last_check + timedelta(seconds=target.every)


def is_due(target: Target, state: TargetState, now: datetime) -> bool:
    due = next_due(target, state)
    return due is None or now >= due - slack(target.every)


@contextmanager
def run_lock(data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)
    with open(data_dir / "delta.lock", "w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AlreadyRunning("another 'delta run' is still in progress") from None
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


class Runner:
    def __init__(self, config: Config, store: Store, mailer: Mailer | None, fetcher: Fetcher = fetch):
        self.config = config
        self.store = store
        self.mailer = mailer
        self.fetcher = fetcher

    def run(self, force: bool = False, only: list[str] | None = None, now: datetime | None = None) -> RunSummary:
        summary = RunSummary()
        targets = [self.config.target(n) for n in only] if only else self.config.targets
        start = time.monotonic()
        for target in targets:
            with target_context(target.name):
                state = self.store.get_state(target.name)
                check_time = now or utcnow()
                if not force and not is_due(target, state, check_time):
                    log.debug("not due until %s (every %s)", next_due(target, state).astimezone().isoformat(timespec="seconds"),
                              format_interval(target.every))
                    summary.skipped.append(target.name)
                    continue
                summary.checked.append(target.name)
                self.check(target, state, check_time, summary)
        log.info(
            "run done in %.1fs: %d checked, %d changed, %d silent, %d baseline, %d failed, %d not due%s",
            time.monotonic() - start, len(summary.checked), len(summary.changed), len(summary.suppressed),
            len(summary.baseline),
            len(summary.failed), len(summary.skipped),
            f", {len(summary.notify_errors)} email error(s)" if summary.notify_errors else "",
        )
        return summary

    def check(self, target: Target, state: TargetState, now: datetime, summary: RunSummary) -> None:
        state.last_check = now
        log.info("checking %s%s%s", target.url,
                 f" selector={target.selector!r}" if target.selector else "",
                 " (browser)" if target.render else "")
        try:
            result = self.fetcher(target, self.config.user_agent)
            text = extract_text(result.html, target.selector, rendered=target.render)
        except (FetchError, ExtractError) as e:
            self._on_failure(target, state, str(e), summary)
        except Exception as e:  # never let one target break the whole run
            log.exception("unexpected error")
            self._on_failure(target, state, f"unexpected {type(e).__name__}: {e}", summary)
        else:
            log.debug("fetched via %s: HTTP %s, %d bytes in %.2fs; extracted %d chars / %d lines, hash %s",
                      result.method, result.status, result.size, result.elapsed, len(text),
                      text.count("\n") + 1, content_hash(text)[:12])
            self._on_success(target, state, summary)
            self._compare(target, text, result.final_url, now, summary)
        self.store.save_state(state)

    def _send(self, kind: str, message: tuple[str, str, str], summary: RunSummary) -> bool:
        """Send an email. Returns True if sent, or if email is not configured (nothing to retry)."""
        subject, text, html_body = message
        if self.mailer is None:
            log.warning("email not configured; would have sent %s email: %s", kind, subject)
            return True
        try:
            self.mailer.send(subject, text, html_body)
            return True
        except NotifyError as e:
            log.error("could not send %s email: %s", kind, e)
            summary.notify_errors.append(f"{kind}: {e}")
            return False

    def _on_failure(self, target: Target, state: TargetState, error: str, summary: RunSummary) -> None:
        state.consecutive_failures += 1
        state.last_error = error
        summary.failed.append(target.name)
        log.warning("check failed (%d/%d in a row): %s", state.consecutive_failures, target.fail_threshold, error)
        if state.consecutive_failures >= target.fail_threshold and not state.failure_notified:
            msg = failure_message(target, state.consecutive_failures, error, state.last_success)
            state.failure_notified = self._send("failure", msg, summary)

    def _on_success(self, target: Target, state: TargetState, summary: RunSummary) -> None:
        if state.consecutive_failures:
            log.info("recovered after %d failed check(s)", state.consecutive_failures)
            if state.failure_notified:
                self._send("recovery", recovery_message(target, state.consecutive_failures), summary)
        state.consecutive_failures = 0
        state.failure_notified = False
        state.last_error = None
        state.last_success = state.last_check

    def _compare(self, target: Target, text: str, url: str, now: datetime, summary: RunSummary) -> None:
        previous = self.store.latest_snapshot(target.name)
        if previous is None:
            sid = self.store.add_snapshot(target.name, text, url, now)
            summary.baseline.append(target.name)
            log.info("first check: stored baseline snapshot #%d (%d chars); no email", sid, len(text))
            return
        if previous.content_hash == content_hash(text):
            log.info("unchanged since %s", previous.taken_at.astimezone().isoformat(timespec="seconds"))
            return
        change = compute_change(previous.content, text)
        if target.notify_on == "added" and not has_new_lines(previous.content, text):
            sid = self.store.add_snapshot(target.name, text, url, now)
            summary.suppressed.append(target.name)
            log.info("changed but nothing added: -%d lines; stored snapshot #%d, no email (notify_on: added)",
                     change.removed, sid)
            return
        log.info("CHANGED: +%d / -%d lines%s", change.added, change.removed,
                 f" ({previous.content!r} -> {text!r})" if change.small else "")
        msg = change_message(target, url, change, previous.taken_at, now)
        if self._send("change", msg, summary):
            sid = self.store.add_snapshot(target.name, text, url, now)
            summary.changed.append(target.name)
            log.debug("stored snapshot #%d", sid)
        else:
            # Keep the old snapshot so the change is detected (and emailed) again next time.
            log.warning("change not recorded because the email failed; will retry on next check")
