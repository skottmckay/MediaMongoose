"""Thumbnails from the Windows shell, for files that are online-only in OneDrive.

Reading such a file downloads it, which is what a thumbnail grid must not do. Explorer shows thumbnails of these
files without downloading them (OneDrive's thumbnail provider supplies them from the cloud), and
IShellItemImageFactory::GetImage gives access to the same thing. ctypes is enough to call it; no extra packages.
This holds for OneDrive's RECALL_ON_DATA_ACCESS placeholders (checked: the file stays online-only, attributes unchanged),
so use library.shell_can_preview before calling image().

The first request for a file often fails with 0x8004B205 (extraction pending) while the shell prepares it, so callers
are expected to retry after a moment.
"""
import os
import sys
import uuid
from ctypes import POINTER, Structure, byref, c_int, c_ubyte, c_ulong, c_void_p, create_string_buffer, sizeof
from ctypes import cast, wintypes

from PIL import Image

SIIGBF_BIGGERSIZEOK, SIIGBF_THUMBNAILONLY = 0x1, 0x8
COINIT_APARTMENTTHREADED = 2


class Unavailable(Exception):
    """The shell has no thumbnail for the file (yet)."""


class GUID(Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", c_ubyte * 8)]


class SIZE(Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


class BITMAP(Structure):
    _fields_ = [("bmType", wintypes.LONG), ("bmWidth", wintypes.LONG), ("bmHeight", wintypes.LONG),
                ("bmWidthBytes", wintypes.LONG), ("bmPlanes", wintypes.WORD), ("bmBitsPixel", wintypes.WORD),
                ("bmBits", c_void_p)]


class BITMAPINFOHEADER(Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


_api = None


def _load():
    global _api
    if _api is None:
        import ctypes
        shell32, gdi32, user32 = ctypes.OleDLL("shell32"), ctypes.WinDLL("gdi32"), ctypes.WinDLL("user32")
        ole32 = ctypes.WinDLL("ole32")
        shell32.SHCreateItemFromParsingName.argtypes = [wintypes.LPCWSTR, c_void_p, POINTER(GUID), POINTER(c_void_p)]
        gdi32.GetObjectW.argtypes = [wintypes.HGDIOBJ, c_int, c_void_p]
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, c_void_p,
                                    c_void_p, wintypes.UINT]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        ole32.CoInitializeEx.argtypes = [c_void_p, wintypes.DWORD]
        ole32.CoInitializeEx.restype = ctypes.c_long
        _api = {"shell32": shell32, "gdi32": gdi32, "user32": user32, "ole32": ole32,
                "get_image": ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, SIZE, c_int, POINTER(wintypes.HBITMAP)),
                "release": ctypes.WINFUNCTYPE(c_ulong, c_void_p),
                "iid": GUID.from_buffer_copy(uuid.UUID("BCC18B79-BA16-442F-80C4-8A59C30C463B").bytes_le)}
    return _api


def _to_image(api, hbitmap):
    gdi32 = api["gdi32"]
    info = BITMAP()
    gdi32.GetObjectW(hbitmap, sizeof(info), byref(info))
    width, height = info.bmWidth, info.bmHeight
    header = BITMAPINFOHEADER(sizeof(BITMAPINFOHEADER), width, -height, 1, 32, 0)  # negative height: top-down
    pixels = create_string_buffer(width * height * 4)
    dc = api["user32"].GetDC(None)
    try:
        gdi32.GetDIBits(dc, hbitmap, 0, height, pixels, byref(header), 0)
    finally:
        api["user32"].ReleaseDC(None, dc)
    image = Image.frombuffer("RGBA", (width, height), pixels, "raw", "BGRA", 0, 1)
    if image.getchannel("A").getextrema() == (0, 0):  # a bitmap without an alpha channel
        return image.convert("RGB")
    return image


def image(path, size):
    """A PIL image of the shell's thumbnail of `path`, at least `size` px on its long side when the shell has one
    that big. Raises Unavailable when there is none. Does not read the file itself."""
    if sys.platform != "win32":
        raise Unavailable("shell thumbnails need Windows")
    api = _load()
    initialised = api["ole32"].CoInitializeEx(None, COINIT_APARTMENTTHREADED) >= 0
    factory, bitmap = c_void_p(), wintypes.HBITMAP()
    try:
        try:
            api["shell32"].SHCreateItemFromParsingName(os.path.abspath(path), None, byref(api["iid"]), byref(factory))
            methods = cast(factory, POINTER(POINTER(c_void_p))).contents  # IUnknown is 0-2, GetImage is 3
            api["get_image"](methods[3])(factory, SIZE(size, size), SIIGBF_BIGGERSIZEOK | SIIGBF_THUMBNAILONLY,
                                         byref(bitmap))
        except OSError as e:
            raise Unavailable("0x%08X" % ((e.winerror or 0) & 0xFFFFFFFF)) from e
        try:
            return _to_image(api, bitmap)
        finally:
            api["gdi32"].DeleteObject(bitmap)
    finally:
        if factory:
            api["release"](cast(factory, POINTER(POINTER(c_void_p))).contents[2])(factory)
        if initialised:
            api["ole32"].CoUninitialize()
