# PC Optimizer - Installation & Setup Guide

Cross-platform low-level resource management, hardware telemetry dashboard, and gaming optimizer.

## Quick Start (Windows)

1. **Launch Directly**:
   Double click the desktop shortcut `PC Optimizer.lnk` or run:
   ```cmd
   pythonw "PC Optimizer.pyw"
   ```

2. **Run Headless via Command Line**:
   ```powershell
   # Check real-time hardware telemetry (JSON)
   python -m pc_optimizer status

   # Flush all background apps out of RAM into Pagefile
   python -m pc_optimizer trim-all

   # Prioritize a game in Real RAM
   python -m pc_optimizer prioritize RustClient.exe

   # Reassign a memory hog to Paging File
   python -m pc_optimizer demote chrome.exe
   ```

3. **Install Dependencies (if installing on a new machine)**:
   ```bash
   pip install -r requirements.txt
   ```

## Linux & macOS Setup

- **Linux**:
  ```bash
  pip install -r requirements.txt
  python3 "PC Optimizer.pyw"
  ```
- **macOS**:
  ```bash
  pip3 install -r requirements.txt
  python3 "PC Optimizer.pyw"
  ```
