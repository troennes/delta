import pytest

from delta.cli import main


@pytest.fixture
def setup(tmp_path, server, smtp_sink, monkeypatch):
    server.set("/p", "<body><h1>Thing</h1><b class=price>10 kr</b></body>")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"""
smtp:
  host: 127.0.0.1
  port: {smtp_sink.port}
  starttls: false
  from: delta@test
  to: me@test
defaults:
  every: 1h
targets:
  - name: thing
    url: {server.url("/p")}
    selector: .price
""")
    monkeypatch.chdir(tmp_path)
    return cfg, server, smtp_sink


def test_run_status_history(setup, capsys):
    cfg, server, smtp = setup
    assert main(["run"]) == 0
    assert main(["run"]) == 0  # not due: no second fetch
    assert len(server.requests) == 1
    server.set("/p", "<body><h1>Thing</h1><b class=price>8 kr</b></body>")
    assert main(["run", "--force"]) == 0
    assert len(smtp.messages) == 1

    capsys.readouterr()
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "thing" in out and "ok" in out and " 2 " in out

    assert main(["history", "thing"]) == 0
    out = capsys.readouterr().out
    assert "2 snapshot(s)" in out and "8 kr" in out and "(baseline)" in out

    assert main(["history", "thing", "--diff", "2"]) == 0
    assert "Old: 10 kr\nNew: 8 kr" in capsys.readouterr().out
    assert main(["history", "thing", "--show", "1"]) == 0
    assert capsys.readouterr().out == "10 kr\n"

    log = (cfg.parent / "logs" / "delta.log").read_text()
    assert "[thing]" in log and "CHANGED" in log and "email sent" in log


def test_test_command_saves_nothing_and_compares(setup, capsys):
    cfg, server, smtp = setup
    assert main(["test", "thing"]) == 0
    out = capsys.readouterr()
    assert out.out == "10 kr\n" and "no stored snapshot" in out.err
    assert not (cfg.parent / "data" / "delta.db").exists() or main(["history", "thing"]) == 0

    main(["run"])
    server.set("/p", "<body><b class=price>9 kr</b></body>")
    capsys.readouterr()
    assert main(["test", "thing"]) == 0
    assert "DIFFERS" in capsys.readouterr().err
    assert main(["test", "thing", "-s", ""]) == 0  # whole page override
    assert main(["test", server.url("/p"), "-s", "b"]) == 0  # ad-hoc URL
    assert capsys.readouterr().out.endswith("9 kr\n")
    assert len(smtp.messages) == 0


def test_test_command_errors(setup, capsys):
    _, server, _ = setup
    assert main(["test", "thing", "-s", ".missing"]) == 1
    assert "matched no elements" in capsys.readouterr().err
    assert main(["test", "nosuch"]) == 2
    assert "known targets: thing" in capsys.readouterr().err


def test_test_email(setup, capsys):
    _, _, smtp = setup
    assert main(["test-email"]) == 0
    assert len(smtp.messages) == 1


def test_config_error_exit_code(tmp_path, capsys):
    (tmp_path / "c.yaml").write_text("targets:\n  - {name: x, url: nope}\n")
    assert main(["-c", str(tmp_path / "c.yaml"), "run"]) == 2
    assert "config error" in capsys.readouterr().err
