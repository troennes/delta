"""Loading and validating config.yaml."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import soupsieve
import yaml

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)

_INTERVAL_RE = re.compile(r"(\d+)([smhdw])")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


class ConfigError(Exception):
    pass


def parse_interval(value: Any) -> int:
    """Parse '90s', '30m', '1h30m', '2d' (or a bare int of seconds) into seconds."""
    if isinstance(value, bool):
        raise ConfigError(f"invalid interval: {value!r}")
    if isinstance(value, int):
        if value <= 0:
            raise ConfigError(f"interval must be positive: {value!r}")
        return value
    text = str(value).strip().lower().replace(" ", "")
    total = 0
    pos = 0
    for m in _INTERVAL_RE.finditer(text):
        if m.start() != pos:
            break
        total += int(m.group(1)) * _UNITS[m.group(2)]
        pos = m.end()
    if pos != len(text) or total <= 0:
        raise ConfigError(f"invalid interval {value!r} (use e.g. '30m', '1h', '1h30m', '2d')")
    return total


def format_interval(seconds: int) -> str:
    parts = []
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if seconds >= size:
            n, seconds = divmod(seconds, size)
            parts.append(f"{n}{unit}")
    return "".join(parts) or "0s"


@dataclass
class SmtpConfig:
    host: str
    port: int
    user: str | None
    password: str | None
    sender: str
    to: list[str]
    starttls: bool = True
    ssl: bool = False
    timeout: float = 30.0


@dataclass
class Target:
    name: str
    url: str
    selector: str | None = None
    render: bool = False
    every: int = 3600
    fail_threshold: int = 3
    timeout: float = 30.0
    headers: dict[str, str] = field(default_factory=dict)
    wait: float = 0.0  # extra seconds to wait after load (render only)
    notify_on: str = "any"  # "any", or "added": email only when the new text has lines the old one lacked


@dataclass
class Config:
    path: Path | None
    data_dir: Path
    log_dir: Path
    log_level: str = "INFO"
    user_agent: str = DEFAULT_USER_AGENT
    smtp: SmtpConfig | None = None
    targets: list[Target] = field(default_factory=list)

    def target(self, name: str) -> Target:
        for t in self.targets:
            if t.name == name:
                return t
        known = ", ".join(t.name for t in self.targets) or "(none)"
        raise ConfigError(f"no target named {name!r}; known targets: {known}")


def load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines, existing env vars win."""
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _check_keys(where: str, data: dict, allowed: set[str]) -> None:
    unknown = set(data) - allowed
    if unknown:
        raise ConfigError(
            f"{where}: unknown key(s) {', '.join(sorted(unknown))}; "
            f"allowed: {', '.join(sorted(allowed))}"
        )


def _require_mapping(where: str, value: Any) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: expected a mapping, got {type(value).__name__}")
    return value


def _parse_smtp(data: dict) -> SmtpConfig:
    _check_keys(
        "smtp",
        data,
        {"host", "port", "user", "password", "password_env", "from", "to", "starttls", "ssl", "timeout"},
    )
    if "host" not in data or "to" not in data:
        raise ConfigError("smtp: 'host' and 'to' are required")
    password = data.get("password")
    if password is None:
        env_name = data.get("password_env", "DELTA_SMTP_PASSWORD")
        password = os.environ.get(env_name)
        if password is None and data.get("user"):
            raise ConfigError(
                f"smtp: no password; set {env_name} in the environment or in .env next to the config"
            )
    to = data["to"]
    if isinstance(to, str):
        to = [to]
    ssl = bool(data.get("ssl", False))
    user = data.get("user")
    sender = data.get("from") or user or to[0]
    return SmtpConfig(
        host=str(data["host"]),
        port=int(data.get("port", 465 if ssl else 587)),
        user=user,
        password=password.replace(" ", "") if password else password,  # Gmail shows app passwords with spaces
        sender=sender,
        to=[str(x) for x in to],
        starttls=bool(data.get("starttls", not ssl)),
        ssl=ssl,
        timeout=float(data.get("timeout", 30)),
    )


TARGET_KEYS = {"name", "url", "selector", "render", "every", "fail_threshold", "timeout", "headers", "wait", "notify_on"}
NOTIFY_ON = ("any", "added")


def _parse_target(data: dict, defaults: dict, index: int) -> Target:
    where = f"targets[{index}]"
    _check_keys(where, data, TARGET_KEYS)
    name = data.get("name")
    if not name or not _NAME_RE.match(str(name)):
        raise ConfigError(f"{where}: 'name' is required and may only contain letters, digits, '_', '.', '-'")
    where = f"target {name!r}"
    url = data.get("url")
    if not url or not str(url).startswith(("http://", "https://")):
        raise ConfigError(f"{where}: 'url' must start with http:// or https://")
    merged = {**defaults, **data}
    selector = merged.get("selector")
    if selector is not None:
        try:
            soupsieve.compile(selector)
        except soupsieve.SelectorSyntaxError as e:
            raise ConfigError(f"{where}: invalid CSS selector {selector!r}: {e}") from None
    threshold = int(merged.get("fail_threshold", 3))
    if threshold < 1:
        raise ConfigError(f"{where}: fail_threshold must be >= 1")
    headers = _require_mapping(f"{where}.headers", merged.get("headers"))
    notify_on = str(merged.get("notify_on", "any")).lower()
    if notify_on not in NOTIFY_ON:
        raise ConfigError(f"{where}: notify_on must be one of {', '.join(NOTIFY_ON)}, not {merged['notify_on']!r}")
    try:
        every = parse_interval(merged.get("every", "1h"))
        wait = parse_interval(merged["wait"]) if merged.get("wait") else 0
    except ConfigError as e:
        raise ConfigError(f"{where}: {e}") from None
    return Target(
        name=str(name),
        url=str(url),
        selector=selector,
        render=bool(merged.get("render", False)),
        every=every,
        fail_threshold=threshold,
        timeout=float(merged.get("timeout", 30)),
        headers={str(k): str(v) for k, v in headers.items()},
        wait=float(wait),
        notify_on=notify_on,
    )


def load_config(path: Path) -> Config:
    path = path.resolve()
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    load_dotenv(path.parent / ".env")
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: invalid YAML: {e}") from None
    data = _require_mapping("top level", data)
    _check_keys("top level", data, {"smtp", "defaults", "targets", "data_dir", "log_dir", "log_level", "user_agent"})

    base = path.parent
    defaults = _require_mapping("defaults", data.get("defaults"))
    _check_keys("defaults", defaults, TARGET_KEYS - {"name", "url"})

    raw_targets = data.get("targets") or []
    if not isinstance(raw_targets, list):
        raise ConfigError("targets: expected a list")
    targets = [_parse_target(_require_mapping(f"targets[{i}]", t), defaults, i) for i, t in enumerate(raw_targets)]
    seen = set()
    for t in targets:
        if t.name in seen:
            raise ConfigError(f"duplicate target name {t.name!r}")
        seen.add(t.name)

    smtp_data = data.get("smtp")
    smtp = _parse_smtp(_require_mapping("smtp", smtp_data)) if smtp_data else None

    level = str(data.get("log_level", "INFO")).upper()
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        raise ConfigError(f"log_level must be DEBUG, INFO, WARNING or ERROR, not {level!r}")

    return Config(
        path=path,
        data_dir=(base / data.get("data_dir", "data")).resolve(),
        log_dir=(base / data.get("log_dir", "logs")).resolve(),
        log_level=level,
        user_agent=str(data.get("user_agent", DEFAULT_USER_AGENT)),
        smtp=smtp,
        targets=targets,
    )
