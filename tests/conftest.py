"""Let the unit tests run where pywin32 is not installed (Linux, macOS).

The suite mocks every COM object, but several backends import ``pythoncom`` /
``win32com`` at module import time. On Windows the real modules are used; off
Windows inert stand-ins are installed so the pure-logic tests can still run.
A few tests that need real pywin32 behaviour still fail off Windows.
"""

from __future__ import annotations

import sys
from unittest.mock import MagicMock

try:  # pragma: no cover - depends on the platform
    import pythoncom  # noqa: F401
except ImportError:  # pragma: no cover

    class _ComError(Exception):
        """Stand-in for pywintypes.com_error."""

    class _Variant:
        """Stand-in for win32com.client.VARIANT."""

        def __init__(self, varianttype: int, value: object) -> None:
            self.varianttype = varianttype
            self.value = value

    _pythoncom = MagicMock()
    _pythoncom.com_error = _ComError
    for _i, _vt in enumerate(
        (
            "VT_EMPTY",
            "VT_NULL",
            "VT_I2",
            "VT_I4",
            "VT_R4",
            "VT_R8",
            "VT_CY",
            "VT_DATE",
            "VT_BSTR",
            "VT_DISPATCH",
            "VT_ERROR",
            "VT_BOOL",
            "VT_VARIANT",
            "VT_UNKNOWN",
        )
    ):
        setattr(_pythoncom, _vt, _i)
    _pythoncom.VT_ARRAY = 0x2000
    _pythoncom.VT_BYREF = 0x4000
    _pywintypes = MagicMock()
    _pywintypes.com_error = _ComError
    _client = MagicMock()
    _client.VARIANT = _Variant
    _win32com = MagicMock()
    _win32com.client = _client
    for _name, _module in (
        ("pythoncom", _pythoncom),
        ("pywintypes", _pywintypes),
        ("win32com", _win32com),
        ("win32com.client", _client),
        ("win32com.client.gencache", MagicMock()),
        ("win32api", MagicMock()),
        ("win32con", MagicMock()),
        ("win32gui", MagicMock()),
        ("win32process", MagicMock()),
    ):
        sys.modules.setdefault(_name, _module)
