import email
import email.policy
from datetime import datetime, timedelta, timezone

import pytest

from delta.config import Config, SmtpConfig, Target
from delta.notify import Mailer, NotifyError
from delta.runner import AlreadyRunning, Runner, run_lock
from delta.store import Store

T0 = datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc)


class FakeMailer:
    def __init__(self):
        self.sent = []
        self.fail = False

    def send(self, subject, text, html_body=None):
        if self.fail:
            raise NotifyError("smtp down")
        self.sent.append((subject, text, html_body))

    @property
    def subjects(self):
        return [s for s, _, _ in self.sent]


def page(price, noise="1"):
    return f"""<html><head><style>.n{noise}{{}}</style></head><body>
    <!-- {noise} --><h1>Item</h1><span class="price">{price}</span><p>Some description.</p></body></html>"""


@pytest.fixture
def env(tmp_path, server):
    server.set("/item", page("100 kr"))
    target = Target(name="item", url=server.url("/item"), selector=".price", every=1800, fail_threshold=2, timeout=5)
    whole = Target(name="whole", url=server.url("/item"), every=3600, timeout=5)
    cfg = Config(path=tmp_path / "config.yaml", data_dir=tmp_path / "data", log_dir=tmp_path / "logs",
                 targets=[target, whole])
    store = Store(cfg.data_dir / "delta.db")
    mailer = FakeMailer()
    yield cfg, store, mailer, server
    store.close()


def test_baseline_then_unchanged_then_change(env):
    cfg, store, mailer, server = env
    runner = Runner(cfg, store, mailer)

    s = runner.run(now=T0)
    assert sorted(s.baseline) == ["item", "whole"] and mailer.sent == []

    # Only noise changes: no email.
    server.set("/item", page("100 kr", noise="2"))
    s = runner.run(force=True, now=T0 + timedelta(hours=1))
    assert s.changed == [] and mailer.sent == []

    server.set("/item", page("89 kr", noise="3"))
    s = runner.run(force=True, now=T0 + timedelta(hours=2))
    assert sorted(s.changed) == ["item", "whole"]
    subj = {x.split()[1].rstrip(":"): x for x in mailer.subjects}
    assert subj["item"] == "[delta] item: 100 kr → 89 kr"
    text = mailer.sent[0][1]
    assert "Old: 100 kr\nNew: 89 kr" in text and server.url("/item") in text
    assert store.count_snapshots("item") == 2

    # Same content again: no new email.
    runner.run(force=True, now=T0 + timedelta(hours=3))
    assert len(mailer.sent) == 2


def test_large_change_uses_diff(env, server):
    cfg, store, mailer, _ = env
    runner = Runner(cfg, store, mailer)
    lines = [f"<p>line {i}</p>" for i in range(10)]
    server.set("/item", "<body>" + "".join(lines) + "</body>")
    runner.run(only=["whole"], now=T0)
    lines[4] = "<p>line four</p>"
    server.set("/item", "<body>" + "".join(lines) + "</body>")
    runner.run(only=["whole"], force=True, now=T0 + timedelta(hours=1))
    (subject, text, html), = mailer.sent
    assert subject == "[delta] whole changed (+1 / -1 lines)"
    assert "-line 4\n+line four" in text
    assert "background:#dafbe1" in html


@pytest.mark.parametrize("old,new", [
    (["a", "b", "c"], ["a", "c"]),        # removed only
    (["a", "b", "c"], ["c", "a", "b"]),   # reordered only
])
def test_notify_on_added_silences_removals(env, server, old, new):
    cfg, store, mailer, _ = env
    cfg.target("whole").notify_on = "added"
    runner = Runner(cfg, store, mailer)
    server.set("/item", "<body>" + "".join(f"<p>{x}</p>" for x in old) + "</body>")
    runner.run(only=["whole"], now=T0)
    server.set("/item", "<body>" + "".join(f"<p>{x}</p>" for x in new) + "</body>")
    s = runner.run(only=["whole"], force=True, now=T0 + timedelta(hours=1))
    assert mailer.sent == [] and s.suppressed == ["whole"] and s.changed == []
    # The new text is stored, so the next diff is against the current page.
    assert store.latest_snapshot("whole").content == "\n".join(new)


@pytest.mark.parametrize("new", [
    ["a", "b", "c", "d"],   # line added
    ["a", "B", "c"],        # line edited in place
])
def test_notify_on_added_emails_new_lines(env, server, new):
    cfg, store, mailer, _ = env
    cfg.target("whole").notify_on = "added"
    runner = Runner(cfg, store, mailer)
    server.set("/item", "<body><p>a</p><p>b</p><p>c</p></body>")
    runner.run(only=["whole"], now=T0)
    server.set("/item", "<body>" + "".join(f"<p>{x}</p>" for x in new) + "</body>")
    s = runner.run(only=["whole"], force=True, now=T0 + timedelta(hours=1))
    assert len(mailer.sent) == 1 and s.changed == ["whole"]


def test_scheduling_respects_interval(env):
    cfg, store, mailer, server = env
    runner = Runner(cfg, store, mailer)
    runner.run(now=T0)
    n = len(server.requests)

    s = runner.run(now=T0 + timedelta(minutes=10))
    assert s.checked == [] and sorted(s.skipped) == ["item", "whole"] and len(server.requests) == n

    # 30m target is due; cron firing a few seconds early still counts.
    s = runner.run(now=T0 + timedelta(minutes=29, seconds=45))
    assert s.checked == ["item"] and s.skipped == ["whole"]

    s = runner.run(now=T0 + timedelta(minutes=60))
    assert s.checked == ["item", "whole"]


def test_failure_threshold_and_recovery(env):
    cfg, store, mailer, server = env
    runner = Runner(cfg, store, mailer)
    runner.run(only=["item"], now=T0)

    server.set("/item", "oops", status=503)
    runner.run(only=["item"], force=True, now=T0 + timedelta(hours=1))
    assert mailer.sent == []  # 1 failure < threshold 2
    st = store.get_state("item")
    assert st.consecutive_failures == 1 and "HTTP 503" in st.last_error

    runner.run(only=["item"], force=True, now=T0 + timedelta(hours=2))
    assert mailer.subjects == ["[delta] item: check failing (2 times in a row)"]
    runner.run(only=["item"], force=True, now=T0 + timedelta(hours=3))
    assert len(mailer.sent) == 1  # notified only once

    server.set("/item", page("100 kr"))
    runner.run(only=["item"], force=True, now=T0 + timedelta(hours=4))
    assert mailer.subjects[-1] == "[delta] item: recovered"
    st = store.get_state("item")
    assert st.consecutive_failures == 0 and not st.failure_notified and st.last_error is None
    assert store.count_snapshots("item") == 1  # content unchanged, no change email


def test_selector_disappearing_is_failure_not_change(env):
    cfg, store, mailer, server = env
    runner = Runner(cfg, store, mailer)
    runner.run(only=["item"], now=T0)
    server.set("/item", "<body><h1>Redesigned</h1></body>")
    s = runner.run(only=["item"], force=True, now=T0 + timedelta(hours=1))
    assert s.failed == ["item"] and s.changed == []
    assert "matched no elements" in store.get_state("item").last_error


def test_connection_refused_is_failure(env):
    cfg, store, mailer, _ = env
    cfg.targets[0].url = "http://127.0.0.1:1/"
    s = Runner(cfg, store, mailer).run(only=["item"], now=T0)
    assert s.failed == ["item"]
    assert "ConnectError" in store.get_state("item").last_error


def test_failed_change_email_is_retried(env):
    cfg, store, mailer, server = env
    runner = Runner(cfg, store, mailer)
    runner.run(only=["item"], now=T0)
    server.set("/item", page("50 kr"))
    mailer.fail = True
    s = runner.run(only=["item"], force=True, now=T0 + timedelta(hours=1))
    assert s.notify_errors and store.count_snapshots("item") == 1
    mailer.fail = False
    s = runner.run(only=["item"], force=True, now=T0 + timedelta(hours=2))
    assert s.changed == ["item"] and mailer.subjects == ["[delta] item: 100 kr → 50 kr"]


def test_unexpected_exception_in_one_target_does_not_stop_others(env):
    cfg, store, mailer, _ = env

    def fetcher(target, ua):
        if target.name == "item":
            raise RuntimeError("boom")
        from delta.fetch import fetch
        return fetch(target, ua)

    s = Runner(cfg, store, mailer, fetcher=fetcher).run(now=T0)
    assert s.failed == ["item"] and s.baseline == ["whole"]
    assert "RuntimeError: boom" in store.get_state("item").last_error


def test_no_mailer_still_records_change(env):
    cfg, store, _, server = env
    runner = Runner(cfg, store, None)
    runner.run(only=["item"], now=T0)
    server.set("/item", page("1 kr"))
    s = runner.run(only=["item"], force=True, now=T0 + timedelta(hours=1))
    assert s.changed == ["item"] and store.count_snapshots("item") == 2


def test_lock_prevents_concurrent_runs(tmp_path):
    with run_lock(tmp_path):
        with pytest.raises(AlreadyRunning):
            with run_lock(tmp_path):
                pass
    with run_lock(tmp_path):  # released
        pass


def test_real_smtp_delivery(env, smtp_sink):
    cfg, store, _, server = env
    mailer = Mailer(SmtpConfig(host="127.0.0.1", port=smtp_sink.port, user=None, password=None,
                               sender="delta@test", to=["me@test"], starttls=False))
    runner = Runner(cfg, store, mailer)
    runner.run(only=["item"], now=T0)
    server.set("/item", page("75 kr"))
    runner.run(only=["item"], force=True, now=T0 + timedelta(hours=1))
    (env_msg,) = smtp_sink.messages
    assert env_msg.rcpt_tos == ["me@test"]
    msg = email.message_from_bytes(env_msg.content, policy=email.policy.default)
    assert msg["Subject"] == "[delta] item: 100 kr → 75 kr"
    assert msg.get_content_type() == "multipart/alternative"
    plain = msg.get_body(("plain",)).get_content().replace("\r\n", "\n")
    assert "\n\nOld: 100 kr\nNew: 75 kr\n" in plain
    assert "75 kr" in msg.get_body(("html",)).get_content()


def test_smtp_connection_error_is_notify_error():
    mailer = Mailer(SmtpConfig(host="127.0.0.1", port=1, user=None, password=None,
                               sender="a@b", to=["a@b"], starttls=False, timeout=2))
    with pytest.raises(NotifyError, match="127.0.0.1:1"):
        mailer.send("s", "t")
