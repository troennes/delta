import pytest

from delta.config import ConfigError, format_interval, load_config, parse_interval


@pytest.mark.parametrize("value,seconds", [
    ("90s", 90), ("30m", 1800), ("1h", 3600), ("1h30m", 5400), ("2d", 172800),
    ("1w", 604800), (" 1H 5M ", 3900), (120, 120),
])
def test_parse_interval(value, seconds):
    assert parse_interval(value) == seconds


@pytest.mark.parametrize("value", ["", "abc", "10", "5x", "m5", "0m", -5, 0, True, "1h-"])
def test_parse_interval_invalid(value):
    with pytest.raises(ConfigError):
        parse_interval(value)


def test_format_interval():
    assert format_interval(5400) == "1h30m"
    assert format_interval(86400) == "1d"


def write(tmp_path, text, env=None):
    p = tmp_path / "config.yaml"
    p.write_text(text)
    if env is not None:
        (tmp_path / ".env").write_text(env)
    return p


FULL = """
smtp:
  host: smtp.gmail.com
  user: me@gmail.com
  password_env: TEST_DELTA_PW
  to: me@gmail.com
defaults:
  every: 2h
  fail_threshold: 5
  notify_on: added
targets:
  - name: a
    url: https://example.com/a
    selector: ".price"
    every: 15m
    notify_on: any
  - name: b
    url: https://example.com/b
    render: true
    wait: 3s
    headers: {Cookie: "x=1"}
"""


def test_full_config(tmp_path, monkeypatch):
    monkeypatch.delenv("TEST_DELTA_PW", raising=False)
    cfg = load_config(write(tmp_path, FULL, env="TEST_DELTA_PW='abcd efgh ijkl mnop'\n"))
    assert cfg.smtp.port == 587 and cfg.smtp.starttls and not cfg.smtp.ssl
    assert cfg.smtp.password == "abcdefghijklmnop"  # spaces from Gmail's display stripped
    assert cfg.smtp.sender == "me@gmail.com" and cfg.smtp.to == ["me@gmail.com"]
    a, b = cfg.targets
    assert (a.every, a.selector, a.fail_threshold, a.render) == (900, ".price", 5, False)
    assert (b.every, b.render, b.wait, b.headers) == (7200, True, 3.0, {"Cookie": "x=1"})
    assert (a.notify_on, b.notify_on) == ("any", "added")
    assert cfg.data_dir == tmp_path / "data" and cfg.log_dir == tmp_path / "logs"


def test_env_var_wins_over_dotenv(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_DELTA_PW", "fromenv")
    cfg = load_config(write(tmp_path, FULL, env="TEST_DELTA_PW=fromfile\n"))
    assert cfg.smtp.password == "fromenv"


def test_missing_password(tmp_path, monkeypatch):
    monkeypatch.delenv("TEST_DELTA_PW", raising=False)
    with pytest.raises(ConfigError, match="TEST_DELTA_PW"):
        load_config(write(tmp_path, FULL))


@pytest.mark.parametrize("body,msg", [
    ("targets:\n  - {name: a, url: https://x, selecter: p}\n", "unknown key.*selecter"),
    ("targets:\n  - {name: a, url: ftp://x}\n", "http"),
    ("targets:\n  - {name: 'bad name', url: https://x}\n", "name"),
    ("targets:\n  - {name: a, url: https://x}\n  - {name: a, url: https://y}\n", "duplicate"),
    ("targets:\n  - {name: a, url: https://x, selector: 'p[['}\n", "invalid CSS selector"),
    ("targets:\n  - {name: a, url: https://x, every: soon}\n", "target 'a'.*invalid interval"),
    ("targets:\n  - {name: a, url: https://x, notify_on: removed}\n", "notify_on must be one of any, added"),
    ("targets: [\n", "invalid YAML"),
    ("bogus: 1\n", "unknown key"),
])
def test_validation_errors(tmp_path, body, msg):
    with pytest.raises(ConfigError, match=msg):
        load_config(write(tmp_path, body))


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.yaml")
