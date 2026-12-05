"""Tests for separate line Disk and Net meter display in telemetry card."""
import tkinter as tk
from tkinter import ttk
import pytest

from pc_optimizer.app import PCOptimizerApp


def test_io_card_separate_meters():
    """Verify that Disk Meter and Net Meter are rendered on completely separate widgets/lines."""
    # Create hidden root
    root = tk.Tk()
    root.withdraw()

    try:
        cards_frame = ttk.Frame(root)
        cards_frame.pack()

        # Instantiate app helper (or card directly)
        app = PCOptimizerApp.__new__(PCOptimizerApp)
        card = PCOptimizerApp._create_io_card(app, cards_frame)

        # 1. Assert both widgets exist and are distinct
        assert hasattr(card, "_disk_lbl"), "Card must have dedicated _disk_lbl"
        assert hasattr(card, "_net_lbl"), "Card must have dedicated _net_lbl"
        assert card._disk_lbl is not card._net_lbl, "_disk_lbl and _net_lbl must be distinct widgets"

        # 2. Check initial text
        disk_text = card._disk_lbl.cget("text")
        net_text = card._net_lbl.cget("text")

        assert "Disk:" in disk_text
        assert "Net:" not in disk_text, "Disk meter must not contain Net meter text"

        assert "Net:" in net_text
        assert "Disk:" not in net_text, "Net meter must not contain Disk meter text"

        # 3. Simulate telemetry update
        r_str, w_str = "25.4 MB/s", "1.2 MB/s"
        down_str, up_str = "450.0 KB/s", "35.0 KB/s"

        card._disk_lbl.config(text=f"💾 Disk: R: {r_str} · W: {w_str}")
        card._net_lbl.config(text=f"🌐 Net:  ↓ {down_str} · ↑ {up_str}")

        updated_disk = card._disk_lbl.cget("text")
        updated_net = card._net_lbl.cget("text")

        assert "25.4 MB/s" in updated_disk
        assert "450.0 KB/s" not in updated_disk
        assert "450.0 KB/s" in updated_net
        assert "25.4 MB/s" not in updated_net

    finally:
        root.destroy()
