import sys

import pytest

from zenith.parser import parse_args


def parse(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["zenith", *argv])
    return parse_args()


def test_help_exits_zero_and_lists_commands(monkeypatch, capsys):
    with pytest.raises(SystemExit) as excinfo:
        parse(monkeypatch, "--help")

    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert "usage: zenith" in out
    assert "shell" in out
    assert "toggle" in out


def test_no_arguments_has_no_command(monkeypatch):
    _, args = parse(monkeypatch)

    assert args.command is None
    assert args.version is False


def test_version_flag(monkeypatch):
    _, args = parse(monkeypatch, "--version")

    assert args.version is True


def test_shell_switch_parses_action_and_target(monkeypatch):
    _, args = parse(monkeypatch, "shell", "switch", "caelestia")

    assert args.command == "shell"
    assert args.action == "switch"
    assert args.target == "caelestia"


def test_toggle_parses_workspace(monkeypatch):
    _, args = parse(monkeypatch, "toggle", "sysmon")

    assert args.command == "toggle"
    assert args.workspace == "sysmon"


def test_screenshot_region_flag(monkeypatch):
    _, args = parse(monkeypatch, "screenshot", "--region")

    assert args.command == "screenshot"
    assert args.region is True
    assert args.freeze is False


def test_unknown_command_exits_with_error(monkeypatch, capsys):
    with pytest.raises(SystemExit) as excinfo:
        parse(monkeypatch, "not-a-command")

    assert excinfo.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
