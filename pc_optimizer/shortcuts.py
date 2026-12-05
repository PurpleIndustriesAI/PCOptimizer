"""Windows Shell & Shortcut Integration Engine.

Ensures that:
1. Start Menu ('Programs') and Desktop shortcuts have complete Windows Shell PropertyStore
   metadata (PKEY_AppUserModel_ID, PKEY_AppUserModel_RelaunchIconResource, and
   PKEY_AppUserModel_RelaunchDisplayNameResource).
2. Live Windows HWNDs have their IPropertyStore configured directly via SHGetPropertyStoreForWindow.

Windows uses these values to group the app and display its packaged icon.
"""

import ctypes
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

APP_ID = "KiroCrew.PCOptimizer"
APP_NAME = "PC Optimizer"
ROOT_DIR = Path(__file__).resolve().parent.parent
# Package local assets remain available after wheel installation. The source
# tree keeps matching copies for portable archives.
ICON_PATH = Path(__file__).resolve().parent / "assets" / "pc-optimizer.ico"
_pyw = Path(sys.executable).with_name('pythonw.exe')
EXE_PATH = _pyw if _pyw.exists() else Path(sys.executable)


def apply_window_property_store(hwnd: int) -> bool:
    """Attach AppUserModelID and RelaunchIconResource directly to a window's HWND PropertyStore."""
    if sys.platform != "win32":
        return False

    initialized = False
    fn_release = None
    p_store = None
    try:
        from ctypes import wintypes
        # This API is exported by Shell32, not Propsys.
        propsys = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32
        ole32.CoInitialize.argtypes = [ctypes.c_void_p]
        ole32.CoInitialize.restype = ctypes.HRESULT
        propsys.SHGetPropertyStoreForWindow.argtypes = [
            wintypes.HWND, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
        ]
        propsys.SHGetPropertyStoreForWindow.restype = ctypes.HRESULT
        initialized = ole32.CoInitialize(None) in (0, 1)
        user32 = ctypes.windll.user32
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        hwnd = user32.GetAncestor(hwnd, 2) or hwnd

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_byte * 8),
            ]

        class PROPERTYKEY(ctypes.Structure):
            _fields_ = [
                ("fmtid", GUID),
                ("pid", wintypes.DWORD),
            ]

        class PROPVARIANT(ctypes.Structure):
            _fields_ = [
                ("vt", ctypes.c_ushort),
                ("wReserved1", wintypes.WORD),
                ("wReserved2", wintypes.WORD),
                ("wReserved3", wintypes.WORD),
                ("pwszVal", wintypes.LPWSTR),
            ]

        IID_IPropertyStore = GUID(0x886D8EEB, 0x8CF2, 0x4446, (ctypes.c_byte * 8)(0x8D, 0x02, 0xCD, 0xBA, 0x1D, 0xBD, 0xCF, 0x99))
        PKEY_AppUserModel_ID = PROPERTYKEY(GUID(0x9F4C2855, 0x9F79, 0x4B39, (ctypes.c_byte * 8)(0xA8, 0xD0, 0xE1, 0xD4, 0x2D, 0xE1, 0xD5, 0xF3)), 5)
        PKEY_AppUserModel_RelaunchIconResource = PROPERTYKEY(GUID(0x9F4C2855, 0x9F79, 0x4B39, (ctypes.c_byte * 8)(0xA8, 0xD0, 0xE1, 0xD4, 0x2D, 0xE1, 0xD5, 0xF3)), 2)
        PKEY_AppUserModel_RelaunchCommand = PROPERTYKEY(GUID(0x9F4C2855, 0x9F79, 0x4B39, (ctypes.c_byte * 8)(0xA8, 0xD0, 0xE1, 0xD4, 0x2D, 0xE1, 0xD5, 0xF3)), 3)
        PKEY_AppUserModel_RelaunchDisplayNameResource = PROPERTYKEY(GUID(0x9F4C2855, 0x9F79, 0x4B39, (ctypes.c_byte * 8)(0xA8, 0xD0, 0xE1, 0xD4, 0x2D, 0xE1, 0xD5, 0xF3)), 4)

        p_store = ctypes.c_void_p()
        hr = propsys.SHGetPropertyStoreForWindow(hwnd, ctypes.byref(IID_IPropertyStore), ctypes.byref(p_store))
        if hr == 0 and p_store.value:
            vtable = ctypes.cast(p_store, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            SetValueProto = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))
            CommitProto = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p)
            ReleaseProto = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)

            native_set = SetValueProto(vtable[6])
            def fn_set(*args):
                result = native_set(*args)
                if result < 0:
                    raise OSError(f"Window property update failed: {result:#x}")
                return result
            fn_commit = CommitProto(vtable[7])
            fn_release = ReleaseProto(vtable[2])

            # 1. AppUserModelID
            pv_id = PROPVARIANT(31, 0, 0, 0, APP_ID)
            fn_set(p_store, ctypes.byref(PKEY_AppUserModel_ID), ctypes.byref(pv_id))

            # 2. RelaunchIconResource
            icon_str = str(ICON_PATH.resolve()) + ",0"
            pv_icon = PROPVARIANT(31, 0, 0, 0, icon_str)
            fn_set(p_store, ctypes.byref(PKEY_AppUserModel_RelaunchIconResource), ctypes.byref(pv_icon))

            # 3. RelaunchDisplayNameResource
            pv_name = PROPVARIANT(31, 0, 0, 0, APP_NAME)
            fn_set(p_store, ctypes.byref(PKEY_AppUserModel_RelaunchDisplayNameResource), ctypes.byref(pv_name))

            # 4. RelaunchCommand (never include --tray so taskbar pin opens the app)
            relaunch_cmd = f'"{sys.executable}"' if getattr(sys, "frozen", False) else f'"{EXE_PATH}" -m pc_optimizer'
            pv_cmd = PROPVARIANT(31, 0, 0, 0, relaunch_cmd)
            fn_set(p_store, ctypes.byref(PKEY_AppUserModel_RelaunchCommand), ctypes.byref(pv_cmd))

            if fn_commit(p_store) < 0:
                return False
            log.debug("Successfully bound PropertyStore to HWND %s", hwnd)
            return True
    except Exception as exc:
        log.debug("Error applying window property store: %s", exc)
    finally:
        if fn_release is not None and p_store and p_store.value:
            fn_release(p_store)
        if initialized:
            ctypes.windll.ole32.CoUninitialize()

    return False


def ensure_start_menu_and_desktop_shortcuts() -> bool:
    """Ensure Start Menu and Desktop shortcuts exist with complete Shell PropertyStore values."""
    if sys.platform != "win32":
        return False

    csharp_creator = r"""
using System;
using System.Runtime.InteropServices;

namespace ShellShortcut {
    [ComImport]
    [Guid("00021401-0000-0000-C000-000000000046")]
    public class ShellLink {}

    [ComImport]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    [Guid("000214F9-0000-0000-C000-000000000046")]
    public interface IShellLinkW {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszFile, int cchMaxPath, out IntPtr pfd, uint fFlags);
        void GetIDList(out IntPtr ppidl);
        void SetIDList(IntPtr pidl);
        void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszName, int cchMaxName);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string pszName);
        void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszDir, int cchMaxPath);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string pszDir);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszArgs, int cchMaxPath);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string pszArgs);
        void GetHotkey(out short pwHotkey);
        void SetHotkey(short wHotkey);
        void GetShowCmd(out int piShowCmd);
        void SetShowCmd(int iShowCmd);
        void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszIconPath, int cchIconPath, out int piIcon);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string pszIconPath, int iIcon);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string pszPathRel, uint dwReserved);
        void Resolve(IntPtr hwnd, uint fFlags);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string pszFile);
    }

    [ComImport]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    [Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")]
    public interface IPropertyStore {
        uint GetCount();
        void GetAt(uint iProp, out PropertyKey pkey);
        void GetValue(ref PropertyKey key, out PropVariant pv);
        void SetValue(ref PropertyKey key, ref PropVariant pv);
        void Commit();
    }

    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    public struct PropertyKey {
        public Guid fmtid;
        public uint pid;
        public PropertyKey(Guid guid, uint id) {
            fmtid = guid;
            pid = id;
        }
    }

    [StructLayout(LayoutKind.Explicit)]
    public struct PropVariant {
        [FieldOffset(0)] public ushort vt;
        [FieldOffset(8)] public IntPtr pwszVal;

        public static PropVariant FromString(string val) {
            PropVariant pv = new PropVariant();
            pv.vt = 31; // VT_LPWSTR
            pv.pwszVal = Marshal.StringToCoTaskMemUni(val);
            return pv;
        }
    }

    [ComImport]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    [Guid("0000010b-0000-0000-C000-000000000046")]
    public interface IPersistFile {
        void GetClassID(out Guid pClassID);
        void IsDirty();
        void Load([MarshalAs(UnmanagedType.LPWStr)] string pszFileName, uint dwMode);
        void Save([MarshalAs(UnmanagedType.LPWStr)] string pszFileName, [MarshalAs(UnmanagedType.Bool)] bool fRemember);
        void SaveCompleted([MarshalAs(UnmanagedType.LPWStr)] string pszFileName);
        void GetCurFile([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder ppszFileName);
    }

    public static class Creator {
        public static void CreateAppShortcut(string targetPath, string args, string iconPath, string workingDir, string appId, string destLnkPath) {
            ShellLink link = new ShellLink();
            IShellLinkW shellLink = (IShellLinkW)link;
            shellLink.SetPath(targetPath);
            if (!string.IsNullOrEmpty(args)) shellLink.SetArguments(args);
            if (!string.IsNullOrEmpty(workingDir)) shellLink.SetWorkingDirectory(workingDir);
            if (!string.IsNullOrEmpty(iconPath)) shellLink.SetIconLocation(iconPath, 0);

            // Set PropertyStore PKEY_AppUserModel_ID
            IPropertyStore propStore = (IPropertyStore)link;
            PropertyKey pkeyAppId = new PropertyKey(new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), 5);
            PropVariant pv = PropVariant.FromString(appId);
            propStore.SetValue(ref pkeyAppId, ref pv);

            // Set PKEY_AppUserModel_RelaunchIconResource
            PropertyKey pkeyIcon = new PropertyKey(new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), 2);
            PropVariant pvIcon = PropVariant.FromString(iconPath + ",0");
            propStore.SetValue(ref pkeyIcon, ref pvIcon);

            // Set PKEY_AppUserModel_RelaunchDisplayNameResource
            PropertyKey pkeyName = new PropertyKey(new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), 4);
            PropVariant pvName = PropVariant.FromString("PC Optimizer");
            propStore.SetValue(ref pkeyName, ref pvName);

            propStore.Commit();

            IPersistFile persistFile = (IPersistFile)link;
            persistFile.Save(destLnkPath, true);
        }
    }
}
"""

    ps_code = f"""
$code = @'
{csharp_creator}
'@
Add-Type -TypeDefinition $code -Language CSharp

$target = '{str(EXE_PATH.resolve() if EXE_PATH.exists() else sys.executable).replace(chr(39), chr(39)*2)}'
$args = "{"" if getattr(sys, 'frozen', False) else '-m pc_optimizer'}"
$icon = '{str(ICON_PATH.resolve()).replace(chr(39), chr(39)*2)}'
$workDir = '{str(ROOT_DIR.resolve()).replace(chr(39), chr(39)*2)}'
$appId = "{APP_ID}"

$startLnk = "$env:APPDATA\\Microsoft\\Windows\\Start Menu\\Programs\\PC Optimizer.lnk"
# The owner keeps shortcuts in the Desktop Apps folder, never loose on the desktop.
$appsDir = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Apps'
New-Item -ItemType Directory -Force -Path $appsDir | Out-Null
$desktopLnk = Join-Path $appsDir 'PC Optimizer.lnk'

[ShellShortcut.Creator]::CreateAppShortcut($target, $args, $icon, $workDir, $appId, $startLnk)
[ShellShortcut.Creator]::CreateAppShortcut($target, $args, $icon, $workDir, $appId, $desktopLnk)
$taskbarLnk = "$env:APPDATA\\Microsoft\\Internet Explorer\\Quick Launch\\User Pinned\\TaskBar\\PC Optimizer.lnk"
if (Test-Path $taskbarLnk) {{
    [ShellShortcut.Creator]::CreateAppShortcut($target, $args, $icon, $workDir, $appId, $taskbarLnk)
}}
"""

    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_code],
            capture_output=True,
            text=True,
            timeout=8,
            creationflags=0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
        )
        if proc.returncode == 0:
            log.info("Start Menu and Desktop shortcuts created successfully with Shell PropertyStore.")
            return True
        else:
            log.debug("Shortcut PowerShell error: %s", proc.stderr)
    except Exception as exc:
        log.debug("Error creating Start Menu and Desktop shortcuts: %s", exc)

    return False
