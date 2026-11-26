"""Command line interface."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from .config import Config, ConfigError, Target, format_interval, load_config, parse_interval
from .diffing import compute_change, has_new_lines, render_text
from .extract import ExtractError, extract_text
from .fetch import FetchError, fetch
from .logsetup import setup_logging, target_context
from .notify import Mailer, NotifyError, local_time
from .runner import AlreadyRunning, Runner, is_due, next_due, run_lock
from .store import Store, content_hash, utcnow

log = logging.getLogger("delta.cli")


def _store(config: Config) -> Store:
    return Store(config.data_dir / "delta.db")


def cmd_run(config: Config, args: argparse.Namespace) -> int:
    if not config.targets:
        log.warning("no targets configured in %s", config.path)
        return 0
    if config.smtp is None:
        log.warning("no 'smtp' section in config: changes are logged but not emailed")
    mailer = Mailer(config.smtp) if config.smtp else None
    try:
        with run_lock(config.data_dir):
            store = _store(config)
            try:
                Runner(config, store, mailer).run(force=args.force, only=args.targets or None)
            finally:
                store.close()
    except AlreadyRunning as e:
        log.warning("%s; skipping this run", e)
    return 0


def _adhoc_target(args: argparse.Namespace) -> Target:
    return Target(
        name="adhoc", url=args.target, selector=args.selector, render=bool(args.render),
        timeout=args.timeout or 30.0, wait=float(parse_interval(args.wait)) if args.wait else 0.0,
    )


def cmd_test(config: Config, args: argparse.Namespace) -> int:
    if args.target.startswith(("http://", "https://")):
        target = _adhoc_target(args)
    else:
        target = config.target(args.target)
        if args.selector is not None:
            target.selector = args.selector or None
        if args.render is not None:
            target.render = args.render
        if args.timeout:
            target.timeout = args.timeout
        if args.wait:
            target.wait = float(parse_interval(args.wait))

    with target_context(target.name):
        try:
            result = fetch(target, config.user_agent)
        except FetchError as e:
            log.error("fetch failed: %s", e)
            return 1
        print(f"# {result.method} fetch: HTTP {result.status}, {result.size} bytes, {result.elapsed:.2f}s",
              file=sys.stderr)
        if result.final_url != target.url:
            print(f"# redirected to {result.final_url}", file=sys.stderr)
        if args.save_html:
            html = result.html if isinstance(result.html, str) else result.html.decode("utf-8", "replace")
            Path(args.save_html).write_text(html)
            print(f"# raw HTML saved to {args.save_html}", file=sys.stderr)
        try:
            text = extract_text(result.html, target.selector, rendered=target.render)
        except ExtractError as e:
            log.error("extraction failed: %s", e)
            return 1

    print(f"# selector: {target.selector or '(none: whole page)'}; "
          f"{len(text)} chars, {text.count(chr(10)) + 1} lines, hash {content_hash(text)[:12]}",
          file=sys.stderr)
    print(text)

    if args.target in {t.name for t in config.targets} and config.path is not None:
        store = _store(config)
        try:
            last = store.latest_snapshot(target.name)
        finally:
            store.close()
        if last is None:
            print("# no stored snapshot yet to compare with", file=sys.stderr)
        elif last.content_hash == content_hash(text):
            print(f"# identical to stored snapshot #{last.id} ({local_time(last.taken_at)})", file=sys.stderr)
        else:
            print(f"# DIFFERS from stored snapshot #{last.id} ({local_time(last.taken_at)}):", file=sys.stderr)
            print(render_text(compute_change(last.content, text)), file=sys.stderr)
            if target.notify_on == "added" and not has_new_lines(last.content, text):
                print("# nothing added, so a real check would not email (notify_on: added)", file=sys.stderr)
    return 0


def cmd_history(config: Config, args: argparse.Namespace) -> int:
    config.target(args.target)  # validate the name
    store = _store(config)
    try:
        if args.show is not None or args.diff is not None:
            sid = args.show if args.show is not None else args.diff
            snap = store.get_snapshot(args.target, sid)
            if snap is None:
                print(f"no snapshot #{sid} for {args.target}", file=sys.stderr)
                return 1
            if args.show is not None:
                print(f"# snapshot #{snap.id} taken {local_time(snap.taken_at)} from {snap.url}", file=sys.stderr)
                print(snap.content)
                return 0
            prev = store.previous_snapshot(args.target, sid)
            if prev is None:
                print(f"# snapshot #{sid} is the baseline; nothing to diff against", file=sys.stderr)
                return 0
            print(f"# #{prev.id} ({local_time(prev.taken_at)}) -> #{snap.id} ({local_time(snap.taken_at)})")
            print(render_text(compute_change(prev.content, snap.content)))
            return 0

        snaps = store.list_snapshots(args.target, args.limit)
        if not snaps:
            print(f"no snapshots yet for {args.target}")
            return 0
        total = store.count_snapshots(args.target)
        print(f"{args.target}: {total} snapshot(s), newest first")
        print(f"{'id':>5}  {'taken':<22} {'chars':>7}  preview")
        for i, s in enumerate(snaps):
            kind = "baseline" if i == len(snaps) - 1 and total == len(snaps) else ""
            preview = s.content.replace("\n", " | ")
            preview = preview[:60] + ("…" if len(preview) > 60 else "")
            print(f"{s.id:>5}  {local_time(s.taken_at):<22} {len(s.content):>7}  {preview}"
                  + (f"  ({kind})" if kind else ""))
        print("\nshow one:  delta history", args.target, "--show ID\n"
              "diff one:  delta history", args.target, "--diff ID   (against the snapshot before it)")
    finally:
        store.close()
    return 0


def cmd_status(config: Config, args: argparse.Namespace) -> int:
    if not config.targets:
        print("no targets configured")
        return 0
    store = _store(config)
    now = utcnow()
    try:
        print(f"{'target':<24} {'every':>6}  {'last check':<22} {'next':<22} {'snaps':>5}  status")
        for t in config.targets:
            st = store.get_state(t.name)
            due = next_due(t, st)
            nxt = "now" if is_due(t, st, now) else local_time(due)
            if st.consecutive_failures:
                status = f"FAILING x{st.consecutive_failures}: {st.last_error}"
            elif st.last_check is None:
                status = "never checked"
            else:
                status = "ok"
            print(f"{t.name:<24} {format_interval(t.every):>6}  {local_time(st.last_check):<22} "
                  f"{nxt:<22} {store.count_snapshots(t.name):>5}  {status}")
    finally:
        store.close()
    return 0


def cmd_test_email(config: Config, args: argparse.Namespace) -> int:
    if config.smtp is None:
        log.error("no 'smtp' section in %s", config.path)
        return 1
    try:
        Mailer(config.smtp).send(
            "[delta] test email",
            f"This is a test email from delta on {os.uname().nodename}.\nIf you can read this, email works.\n",
        )
    except NotifyError as e:
        log.error("%s", e)
        return 1
    print(f"test email sent to {', '.join(config.smtp.to)}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="delta", description="Monitor web pages for visible content changes.")
    p.add_argument("-c", "--config", default=os.environ.get("DELTA_CONFIG", "config.yaml"),
                   help="config file (default: $DELTA_CONFIG or ./config.yaml)")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging to console and log file")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", help="check all targets that are due (run this from cron)")
    r.add_argument("--force", action="store_true", help="check even if not due yet")
    r.add_argument("targets", nargs="*", help="only these targets")

    t = sub.add_parser("test", help="fetch a target (or a URL) and print the extracted text; saves nothing")
    t.add_argument("target", help="target name from the config, or a URL")
    t.add_argument("-s", "--selector", help="override the CSS selector ('' for whole page)")
    t.add_argument("--render", action=argparse.BooleanOptionalAction, default=None,
                   help="use the headless browser (--no-render to force plain HTTP)")
    t.add_argument("--timeout", type=float, help="timeout in seconds")
    t.add_argument("--wait", help="extra wait after load when rendering, e.g. 3s")
    t.add_argument("--save-html", metavar="FILE", help="also save the raw fetched HTML")

    h = sub.add_parser("history", help="list stored snapshots of a target")
    h.add_argument("target")
    h.add_argument("-n", "--limit", type=int, default=20)
    g = h.add_mutually_exclusive_group()
    g.add_argument("--show", type=int, metavar="ID", help="print a snapshot's full text")
    g.add_argument("--diff", type=int, metavar="ID", help="diff a snapshot against the one before it")

    sub.add_parser("status", help="show each target's last check, next due time and failures")
    sub.add_parser("test-email", help="send a test email using the smtp settings")
    return p


COMMANDS = {
    "run": cmd_run, "test": cmd_test, "history": cmd_history,
    "status": cmd_status, "test-email": cmd_test_email,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config_path = Path(args.config)
    adhoc = args.command == "test" and args.target.startswith(("http://", "https://"))

    try:
        if adhoc and not config_path.is_file():
            config = Config(path=None, data_dir=Path("data"), log_dir=Path("logs"))
        else:
            config = load_config(config_path)
    except ConfigError as e:
        print(f"delta: config error: {e}", file=sys.stderr)
        return 2

    # Interactive commands always show INFO on the console; 'run' is quiet under cron.
    console_level = None if args.command == "run" else logging.INFO
    log_dir = config.log_dir if config.path else None
    log_file = setup_logging(log_dir, config.log_level, args.verbose, console_level)
    log.debug("delta %s, config %s, log %s", args.command, config.path, log_file)

    try:
        return COMMANDS[args.command](config, args)
    except ConfigError as e:
        log.error("%s", e)
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception:
        log.exception("unexpected error in '%s'", args.command)
        return 1


if __name__ == "__main__":
    sys.exit(main())
