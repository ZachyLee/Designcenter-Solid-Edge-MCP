"""Call a COM method with every parameter type spelled out.

pywin32's late-bound call guesses each argument's VARIANT type. For a few
Solid Edge methods the guess is refused: ``AssemblyDocument.CheckInterference``
(an enum out-pointer, then optional VARIANTs, then two in/out object arrays) and
``Model.SyncRadiate`` (optional arrays the late-bound call cannot leave out)
answer E_INVALIDARG or DISP_E_TYPEMISMATCH to every late-bound shape (Solid
Edge 2026). ``IDispatch.InvokeTypes`` with an explicit type per parameter works.

The numbers are the ``pythoncom`` constants, written out so this module also
loads where pywin32 is not installed.
"""

from __future__ import annotations

from typing import Any

VT_I4 = 3
VT_R8 = 5
VT_DISPATCH = 9
VT_BOOL = 11
VT_VARIANT = 12
VT_VOID = 24
VT_ARRAY = 0x2000
VT_BYREF = 0x4000

# PARAMFLAG_FIN, PARAMFLAG_FOUT, and both.
IN = 1
OUT = 2
IN_OUT = 3

_DISPATCH_METHOD = 1
_DISPATCH_PROPERTYGET = 2
_DISPATCH_PROPERTYPUT = 4

ParamType = tuple[int, int]


def invoke_method(obj: Any, name: str, types: tuple[ParamType, ...], *args: Any) -> Any:
    """Call ``obj.name(*args)`` with ``types`` as (VARIANT type, PARAMFLAG) per parameter.

    Returns what Solid Edge filled into the out parameters: one value, or a tuple.
    """
    ole = obj._oleobj_
    dispid = ole.GetIDsOfNames(0, name)
    return ole.InvokeTypes(dispid, 0, _DISPATCH_METHOD, (VT_VOID, 0), types, *args)


def put_indexed(obj: Any, name: str, index: int, value: Any) -> None:
    """Assign ``obj.name(index) = value``, which Python has no way to write for a COM object."""
    ole = obj._oleobj_
    ole.Invoke(ole.GetIDsOfNames(0, name), 0, _DISPATCH_PROPERTYPUT, False, index, value)


class Member:
    """One member, read from many objects of the same kind.

    A late-bound call looks a name up anew on every object, which took 80 % of the time of reading
    700 lines of a drawing (Solid Edge 2026). Here it is looked up once. Use a new ``Member`` for
    each kind of object. ``out`` is the number of double out parameters of a method without others.
    """

    def __init__(self, name: str, out: int = 0) -> None:
        self.name = name
        self.out = out
        self._dispid: int | None = None

    def __call__(self, obj: Any, *args: Any) -> Any:
        ole = getattr(obj, "_oleobj_", obj)
        if getattr(ole, "InvokeTypes", None) is None:  # a stand-in of a test
            value = getattr(obj, self.name)
            return value(*args) if callable(value) else value
        if self._dispid is None:
            self._dispid = ole.GetIDsOfNames(0, self.name)
        if self.out:
            types = ((VT_BYREF | VT_R8, OUT),) * self.out
            return ole.InvokeTypes(self._dispid, 0, _DISPATCH_METHOD, (VT_VOID, 0), types)
        return ole.Invoke(self._dispid, 0, _DISPATCH_METHOD | _DISPATCH_PROPERTYGET, True, *args)
