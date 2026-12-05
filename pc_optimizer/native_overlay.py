"""A Windows warning surface created without activation capability."""
import ctypes
from ctypes import wintypes as wt
import os


def set_tk_activation_allowed(root, allowed):
    """Keep the hidden application root from accepting startup activation."""
    # Tk can explicitly activate a disabled-looking hidden wrapper even when
    # WS_EX_NOACTIVATE is set. Preserve the disabled state through Tk itself.
    root.attributes('-disabled', not allowed)
    u=ctypes.WinDLL('user32',use_last_error=True)
    u.GetAncestor.argtypes=[wt.HWND,wt.UINT];u.GetAncestor.restype=wt.HWND
    u.GetWindowLongPtrW.argtypes=[wt.HWND,ctypes.c_int];u.GetWindowLongPtrW.restype=ctypes.c_ssize_t
    u.SetWindowLongPtrW.argtypes=[wt.HWND,ctypes.c_int,ctypes.c_ssize_t];u.SetWindowLongPtrW.restype=ctypes.c_ssize_t
    u.SetWindowPos.argtypes=[wt.HWND,wt.HWND,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,wt.UINT]
    u.SetWindowPos.restype=wt.BOOL
    child=int(root.winfo_id())
    for hwnd in {child,int(u.GetAncestor(child,2) or child)}:
        original=u.GetWindowLongPtrW(hwnd,-20)
        desired=(original & ~0x08000000) if allowed else (original | 0x08000000)
        u.SetWindowLongPtrW(hwnd,-20,desired)
        if u.GetWindowLongPtrW(hwnd,-20)!=desired:raise OSError('Window activation policy was rejected')
        u.SetWindowPos(hwnd,0,0,0,0,0,0x0001|0x0002|0x0004|0x0010|0x0020|0x0200)


class NativeWarningWindow:
    def __init__(self):
        self.u=ctypes.WinDLL('user32',use_last_error=True)
        self.g=ctypes.WinDLL('gdi32',use_last_error=True)
        self.k=ctypes.WinDLL('kernel32',use_last_error=True)
        self.hwnd=None;self.text='';self.position=None;self.alpha=None
        self.callback_type=ctypes.WINFUNCTYPE(ctypes.c_ssize_t,wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM)
        class WindowClass(ctypes.Structure):
            _fields_=[('style',wt.UINT),('proc',self.callback_type),('class_extra',ctypes.c_int),('window_extra',ctypes.c_int),
                      ('instance',wt.HINSTANCE),('icon',wt.HICON),('cursor',wt.HANDLE),('brush',wt.HBRUSH),('menu',wt.LPCWSTR),('name',wt.LPCWSTR)]
        class Paint(ctypes.Structure):
            _fields_=[('hdc',wt.HDC),('erase',wt.BOOL),('rect',wt.RECT),('restore',wt.BOOL),('update',wt.BOOL),('reserved',ctypes.c_byte*32)]
        self.Paint=Paint
        bindings={
            'CreateWindowExW':([wt.DWORD,wt.LPCWSTR,wt.LPCWSTR,wt.DWORD,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,wt.HWND,wt.HMENU,wt.HINSTANCE,ctypes.c_void_p],wt.HWND),
            'RegisterClassW':([ctypes.POINTER(WindowClass)],wt.ATOM),
            'UnregisterClassW':([wt.LPCWSTR,wt.HINSTANCE],wt.BOOL),
            'DefWindowProcW':([wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM],ctypes.c_ssize_t),
            'BeginPaint':([wt.HWND,ctypes.POINTER(Paint)],wt.HDC),
            'EndPaint':([wt.HWND,ctypes.POINTER(Paint)],wt.BOOL),
            'FillRect':([wt.HDC,ctypes.POINTER(wt.RECT),wt.HBRUSH],ctypes.c_int),
            'DrawTextW':([wt.HDC,wt.LPCWSTR,ctypes.c_int,ctypes.POINTER(wt.RECT),wt.UINT],ctypes.c_int),
            'GetClientRect':([wt.HWND,ctypes.POINTER(wt.RECT)],wt.BOOL),
            'GetWindowRect':([wt.HWND,ctypes.POINTER(wt.RECT)],wt.BOOL),
            'GetWindowLongPtrW':([wt.HWND,ctypes.c_int],ctypes.c_ssize_t),
            'SetWindowLongPtrW':([wt.HWND,ctypes.c_int,ctypes.c_ssize_t],ctypes.c_ssize_t),
            'ShowWindow':([wt.HWND,ctypes.c_int],wt.BOOL),
            'SetWindowPos':([wt.HWND,wt.HWND,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,wt.UINT],wt.BOOL),
            'GetForegroundWindow':([],wt.HWND),
            'SetLayeredWindowAttributes':([wt.HWND,wt.COLORREF,ctypes.c_ubyte,wt.DWORD],wt.BOOL),
            'InvalidateRect':([wt.HWND,ctypes.POINTER(wt.RECT),wt.BOOL],wt.BOOL),
            'UpdateWindow':([wt.HWND],wt.BOOL),'DestroyWindow':([wt.HWND],wt.BOOL),
            'IsWindowVisible':([wt.HWND],wt.BOOL),
        }
        for name,(args,res) in bindings.items():
            fn=getattr(self.u,name);fn.argtypes=args;fn.restype=res
        for name,args,res in [('CreateSolidBrush',[wt.COLORREF],wt.HBRUSH),('DeleteObject',[wt.HGDIOBJ],wt.BOOL),
                              ('SetTextColor',[wt.HDC,wt.COLORREF],wt.COLORREF),('SetBkMode',[wt.HDC,ctypes.c_int],ctypes.c_int),
                              ('GetStockObject',[ctypes.c_int],wt.HGDIOBJ),('SelectObject',[wt.HDC,wt.HGDIOBJ],wt.HGDIOBJ)]:
            fn=getattr(self.g,name);fn.argtypes=args;fn.restype=res
        self.k.GetModuleHandleW.argtypes=[wt.LPCWSTR];self.k.GetModuleHandleW.restype=wt.HMODULE
        self.instance=self.k.GetModuleHandleW(None)
        self.class_name=f'PCOptimizerWarning{os.getpid()}_{id(self)}'
        self.brush=self.g.CreateSolidBrush(0x0A0404)
        self.callback=self.callback_type(self._message)
        self.cls=WindowClass(0,self.callback,0,0,self.instance,None,None,self.brush,None,self.class_name)
        if not self.u.RegisterClassW(ctypes.byref(self.cls)):raise OSError(ctypes.get_last_error(),'RegisterClassW failed')

    def _message(self,hwnd,message,wparam,lparam):
        if message==0x21:return 3  # WM_MOUSEACTIVATE: MA_NOACTIVATE
        if message==0x84:return -1 # WM_NCHITTEST: HTTRANSPARENT
        if message==0x0F:
            paint=self.Paint();dc=self.u.BeginPaint(hwnd,ctypes.byref(paint))
            if dc:
                rect=wt.RECT();self.u.GetClientRect(hwnd,ctypes.byref(rect))
                self.u.FillRect(dc,ctypes.byref(rect),self.brush)
                rect.left+=8;rect.top+=6;rect.right-=8;rect.bottom-=6
                self.g.SetBkMode(dc,1);self.g.SetTextColor(dc,0x8282C8)
                old=self.g.SelectObject(dc,self.g.GetStockObject(17))
                self.u.DrawTextW(dc,self.text,-1,ctypes.byref(rect),0x0010|0x0800)
                self.g.SelectObject(dc,old);self.u.EndPaint(hwnd,ctypes.byref(paint))
            return 0
        return self.u.DefWindowProcW(hwnd,message,wparam,lparam)

    def show(self,headline,why,position,alpha):
        x,y,w,h=position
        before=int(self.u.GetForegroundWindow() or 0)
        click_through_ex=0x08000000|0x00080000|0x20|0x80|0x8  # NOACTIVATE|LAYERED|TRANSPARENT|TOOLWINDOW|TOPMOST
        disabled_popup=0x80000000|0x08000000  # WS_POPUP|WS_DISABLED
        created=False
        if not self.hwnd:
            # No visible flag. Initial coordinates are already on the safe display.
            self.hwnd=self.u.CreateWindowExW(click_through_ex,self.class_name,
                                            'PCOptimizer PerfWarningOverlay',disabled_popup,x,y,w,h,None,None,self.instance,None)
            if not self.hwnd:raise OSError(ctypes.get_last_error(),'CreateWindowExW failed')
            created=True
        # Enforce and verify click-through extended style + WS_DISABLED on every show.
        cur_ex=int(self.u.GetWindowLongPtrW(self.hwnd,-20))
        cur_st=int(self.u.GetWindowLongPtrW(self.hwnd,-16))
        style_changed=False
        if (cur_ex & click_through_ex)!=click_through_ex:
            self.u.SetWindowLongPtrW(self.hwnd,-20,cur_ex|click_through_ex)
            style_changed=True
        if not (cur_st & 0x08000000):
            self.u.SetWindowLongPtrW(self.hwnd,-16,cur_st|0x08000000)
            style_changed=True
        verified_ex=int(self.u.GetWindowLongPtrW(self.hwnd,-20))
        verified_st=int(self.u.GetWindowLongPtrW(self.hwnd,-16))
        click_through_ok=((verified_ex & (0x00080000|0x20|0x08000000))==(0x00080000|0x20|0x08000000)) and bool(verified_st & 0x08000000)
        new_text=headline+'\n'+why
        text_changed=(new_text!=self.text)
        self.text=new_text
        if created or self.alpha!=alpha or style_changed:
            if not self.u.SetLayeredWindowAttributes(self.hwnd,0,round(alpha*255),2):raise OSError('Overlay alpha rejected')
            self.alpha=alpha
        was_visible=bool(self.u.IsWindowVisible(self.hwnd))
        if created or not was_visible or self.position!=position or style_changed:
            swp_flags=0x0010|0x0200|(0x0020 if style_changed else 0)
            if not self.u.SetWindowPos(self.hwnd,wt.HWND(-1),x,y,w,h,swp_flags):raise OSError('Overlay placement rejected')
            rect=wt.RECT()
            if not self.u.GetWindowRect(self.hwnd,ctypes.byref(rect)) or (rect.left,rect.top,rect.right-rect.left,rect.bottom-rect.top)!=position:
                self.hide();raise OSError('Overlay placement could not be verified')
            self.position=position
            if not was_visible:
                self.u.ShowWindow(self.hwnd,4)
        if created or not was_visible or text_changed or style_changed:
            self.u.InvalidateRect(self.hwnd,None,False);self.u.UpdateWindow(self.hwnd)
        after=int(self.u.GetForegroundWindow() or 0)
        if after==int(self.hwnd):
            self.hide();raise OSError('Overlay became foreground; kept hidden')
        return {'hwnd':int(self.hwnd),'visible':bool(self.u.IsWindowVisible(self.hwnd)),
                'rect':list(position),'placement_verified':True,'focus_unchanged_observed':before==after,
                'click_through_verified':click_through_ok,'ex_style':f'0x{verified_ex & 0xFFFFFFFF:08X}',
                'style':f'0x{verified_st & 0xFFFFFFFF:08X}','renderer':'native_noactivate'}

    def hide(self):
        if self.hwnd:self.u.ShowWindow(self.hwnd,0)

    def close(self):
        if self.hwnd:self.u.DestroyWindow(self.hwnd);self.hwnd=None
        self.u.UnregisterClassW(self.class_name,self.instance)
        if self.brush:self.g.DeleteObject(self.brush);self.brush=None
