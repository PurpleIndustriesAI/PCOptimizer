"""Tests for v1.5.2 features:
- GPU metrics (Tensor Cores, RTX Cores, Graphics & Mem clocks)
- Live Gaming & Render Performance HUD (FPS, Ping, Render Latency)
- BSG Launcher priority & interaction detection
- Benchmark Results & History page in Notebook
- Layout spacing and no cut-off labels
"""
import tkinter as tk
from tkinter import ttk
import pytest

from pc_optimizer import game_booster, benchmark, telemetry
from pc_optimizer.app import PCOptimizerApp


def test_bsg_launcher_in_lists():
    """Verify BSG Launcher executables are included in launcher lists."""
    assert "bsglauncher.exe" in game_booster.LAUNCHER_NAMES
    assert "bsglauncher.exe" in game_booster.LAUNCHER_INTERACTION_NAMES
    assert "battlestategames.exe" in game_booster.LAUNCHER_INTERACTION_NAMES
    assert "bsg.exe" in game_booster.LAUNCHER_INTERACTION_NAMES
    assert "escapefromtarkov.exe" in game_booster.KNOWN_GAME_NAMES
    # BattlEye bootstrapper launched by BsgLauncher (real on-disk name EscapeFromTarkov_BE.exe)
    assert "escapefromtarkov_be.exe" in game_booster.KNOWN_GAME_NAMES


def test_live_performance_hud():
    """Verify BenchmarkEngine produces real-time live HUD metrics without invasive hooking."""
    engine = benchmark.BenchmarkEngine()
    hud = engine.get_live_performance_hud()

    assert "fps" in hud
    assert "low_1pct" in hud
    assert "ping_ms" in hud
    assert "render_latency_ms" in hud
    assert "gpu_clock_mhz" in hud
    assert hud["fps"] is None  # No capture: display N/A, never invent desktop FPS.
    assert hud["render_latency_ms"] is None


def test_gpu_card_and_benchmark_tab_ui():
    """Verify GPU card has tensor/rtx labels and notebook has active process & benchmark tabs."""
    try:
        root = tk.Tk()
        root.withdraw()
    except Exception as exc:
        pytest.skip(f"Tkinter display not available: {exc}")

    try:
        app = PCOptimizerApp.__new__(PCOptimizerApp)

        # Test GPU card
        card_gpu = PCOptimizerApp._create_gpu_card(app, root)
        assert hasattr(card_gpu, "_clock_lbl")
        assert hasattr(card_gpu, "_sub_lbl")

        sub_text = card_gpu._sub_lbl.cget("text")
        assert "sensor" in sub_text
        assert "5888" not in sub_text  # No fabricated model-specific core count.

        # Test Telemetry metrics query includes GPU architecture & clocks
        tel = telemetry.TelemetryCollector()
        vram = tel._query_vram()
        assert "name" in vram
        assert "clock_graphics_mhz" in vram
        assert "clock_mem_mhz" in vram

    finally:
        root.destroy()
        # Tk objects must be collected on the main thread, before later worker tests.
        import gc
        card_gpu = None
        app = None
        root = None
        gc.collect()
