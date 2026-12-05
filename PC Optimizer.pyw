#!/usr/bin/env python3
"""PC Optimizer - Desktop Entry Point.

Runs silently via pythonw without opening a command prompt window.
"""
import os
import sys
from pathlib import Path

# Ensure package directory is on path
root_dir = Path(__file__).resolve().parent
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from pc_optimizer.app import main

if __name__ == "__main__":
    main()
