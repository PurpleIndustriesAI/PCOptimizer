"""Tests for Autostart and CLI interfaces."""
import json
import pytest

from pc_optimizer import autostart, cli


def test_autostart_command_string():
    cmd = autostart._get_launch_command()
    assert "PC Optimizer.pyw" in cmd
    assert "--tray" in cmd


def test_autostart_query():
    state = autostart.is_autostart_enabled()
    assert isinstance(state, bool)


def test_cli_status():
    status = cli.cmd_status()
    assert status["app"] == "PC Optimizer"
    assert "metrics" in status
    assert "vram" in status["metrics"]
    assert "ram" in status["metrics"]
    assert "cpu" in status["metrics"]
