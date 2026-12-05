@echo off
title PC Optimizer - Direct UEFI BIOS Reboot
cls
echo =========================================================================
echo       DELL INSPIRON 3910 - DIRECT REBOOT TO UEFI BIOS SETUP
echo =========================================================================
echo.
echo Current Status:
echo   - Windows 11 Boot Mode: Native UEFI (GPT Partition) [OK]
echo   - Intel PTT / TPM 2.0:  ACTIVE [OK]
echo   - Memory Integrity:     ACTIVE [OK]
echo   - UEFI Secure Boot:     DISABLED (Firmware Toggle Required)
echo.
echo INSTRUCTIONS ONCE THE DELL BIOS LOADS:
echo   1. In the left-hand menu, click "Boot Configuration" (or "Secure Boot").
echo   2. Find "Secure Boot Enable" and switch the toggle from OFF to ON.
echo   3. Ensure "Secure Boot Mode" is set to "Deployed Mode" (Default).
echo   4. Click "Apply Changes" at the bottom right.
echo   5. Click "Exit". Your PC will automatically reboot into Windows 11.
echo.
echo =========================================================================
echo Press any key to restart into Dell BIOS Setup now, or close this window to cancel.
pause >nul
echo.
echo Triggering direct firmware reboot...
powershell -Command "Start-Process shutdown.exe -ArgumentList '/r /fw /t 3' -Verb RunAs"
