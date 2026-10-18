"""Building and sending notification emails."""

from __future__ import annotations

import html
import logging
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from .config import SmtpConfig, Target
from .diffing import MAX_DIFF_LINES, Change, render_text

log = logging.getLogger(__name__)


class NotifyError(Exception):
    pass


def local_time(dt: datetime | None) -> str:
    return dt.astimezone().strftime("%Y-%m-%d %H:%M %Z") if dt else "never"


class Mailer:
    def __init__(self, cfg: SmtpConfig):
        self.cfg = cfg

    def send(self, subject: str, text: str, html_body: str | None = None) -> None:
        cfg = self.cfg
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = cfg.sender
        msg["To"] = ", ".join(cfg.to)
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain="delta.local")
        msg.set_content(text)
        if html_body:
            msg.add_alternative(html_body, subtype="html")

        log.debug("SMTP %s:%d (ssl=%s starttls=%s) as %s -> %s",
                  cfg.host, cfg.port, cfg.ssl, cfg.starttls, cfg.user, cfg.to)
        context = ssl.create_default_context()
        try:
            if cfg.ssl:
                server = smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=cfg.timeout, context=context)
            else:
                server = smtplib.SMTP(cfg.host, cfg.port, timeout=cfg.timeout)
            with server:
                if cfg.starttls and not cfg.ssl:
                    server.starttls(context=context)
                if cfg.user:
                    server.login(cfg.user, cfg.password or "")
                server.send_message(msg)
        except smtplib.SMTPAuthenticationError as e:
            raise NotifyError(
                f"SMTP login failed for {cfg.user}: {e.smtp_code} {e.smtp_error.decode(errors='replace')} "
                "(for Gmail, use an App Password, not your account password)"
            ) from None
        except (smtplib.SMTPException, OSError) as e:
            raise NotifyError(f"sending email via {cfg.host}:{cfg.port} failed: {type(e).__name__}: {e}") from None
        log.info("email sent: %s", subject)


# --- message builders: each returns (subject, text, html) ---

_STYLE = "font-family: -apple-system, Segoe UI, Roboto, sans-serif; font-size: 14px; color: #222;"
_PRE = ("font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 13px; "
        "background: #f6f8fa; padding: 10px; border-radius: 6px; white-space: pre-wrap;")


def _html_page(title: str, body: str) -> str:
    return f'<html><body style="{_STYLE}"><h2 style="margin:0 0 12px">{html.escape(title)}</h2>{body}</body></html>'


def _meta_rows(rows: list[tuple[str, str]]) -> str:
    cells = "".join(
        f'<tr><td style="color:#666;padding:2px 12px 2px 0;vertical-align:top">{html.escape(k)}</td>'
        f"<td>{v}</td></tr>"
        for k, v in rows
    )
    return f'<table style="border-collapse:collapse;margin-bottom:14px">{cells}</table>'


def change_message(target: Target, url: str, change: Change,
                   old_time: datetime, new_time: datetime) -> tuple[str, str, str]:
    if change.small and "\n" not in change.old + change.new:
        subject = f"[delta] {target.name}: {_short(change.old)} → {_short(change.new)}"
    else:
        subject = f"[delta] {target.name} changed (+{change.added} / -{change.removed} lines)"

    header = [
        f"{target.name} changed.",
        "",
        f"URL:      {url}",
    ]
    if target.selector:
        header.append(f"Selector: {target.selector}")
    header += [f"Previous: {local_time(old_time)}", f"Detected: {local_time(new_time)}", ""]
    text = "\n".join(header) + "\n" + render_text(change) + "\n"

    link = f'<a href="{html.escape(url)}">{html.escape(url)}</a>'
    rows = [("URL", link)]
    if target.selector:
        rows.append(("Selector", f"<code>{html.escape(target.selector)}</code>"))
    rows += [("Previous", html.escape(local_time(old_time))), ("Detected", html.escape(local_time(new_time)))]

    if change.small:
        body = (
            f'<p style="margin:4px 0;color:#666">Old</p>'
            f'<div style="{_PRE};background:#ffebe9;text-decoration:line-through">{html.escape(change.old)}</div>'
            f'<p style="margin:10px 0 4px;color:#666">New</p>'
            f'<div style="{_PRE};background:#dafbe1;font-weight:600">{html.escape(change.new)}</div>'
        )
    else:
        lines = []
        for line in change.diff_lines:
            esc = html.escape(line)
            if line.startswith("+"):
                lines.append(f'<span style="background:#dafbe1;display:block">{esc}</span>')
            elif line.startswith("-"):
                lines.append(f'<span style="background:#ffebe9;display:block">{esc}</span>')
            elif line.startswith("@@"):
                lines.append(f'<span style="color:#6639ba;display:block">{esc}</span>')
            else:
                lines.append(f'<span style="display:block">{esc}</span>')
        if change.truncated:
            lines.append(f"<em>… diff truncated at {MAX_DIFF_LINES} lines</em>")
        body = (
            f"<p>{change.added} line(s) added, {change.removed} line(s) removed:</p>"
            f'<div style="{_PRE}">{"".join(lines)}</div>'
        )
    return subject, text, _html_page(f"{target.name} changed", _meta_rows(rows) + body)


def failure_message(target: Target, failures: int, error: str, last_success: datetime | None) -> tuple[str, str, str]:
    subject = f"[delta] {target.name}: check failing ({failures} times in a row)"
    text = (
        f"Checking {target.name} has failed {failures} times in a row.\n\n"
        f"URL:          {target.url}\n"
        f"Last error:   {error}\n"
        f"Last success: {local_time(last_success)}\n\n"
        "You will get one more email when it recovers. See the log file for details,\n"
        f"or run: delta test {target.name} -v\n"
    )
    rows = [
        ("URL", f'<a href="{html.escape(target.url)}">{html.escape(target.url)}</a>'),
        ("Last error", f"<code>{html.escape(error)}</code>"),
        ("Last success", html.escape(local_time(last_success))),
    ]
    body = (_meta_rows(rows) + "<p>You will get one more email when it recovers. Debug with "
            f"<code>delta test {html.escape(target.name)} -v</code>.</p>")
    return subject, text, _html_page(f"{target.name}: check failing", body)


def recovery_message(target: Target, failures: int) -> tuple[str, str, str]:
    subject = f"[delta] {target.name}: recovered"
    text = f"Checking {target.name} works again after {failures} failed attempt(s).\n\nURL: {target.url}\n"
    body = (f"<p>Checking works again after {failures} failed attempt(s).</p>"
            + _meta_rows([("URL", f'<a href="{html.escape(target.url)}">{html.escape(target.url)}</a>')]))
    return subject, text, _html_page(f"{target.name}: recovered", body)


def _short(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
