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

import functools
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
#: An array of doubles that Solid Edge fills.
FILLED: ParamType = (VT_BYREF | VT_ARRAY | VT_R8, IN_OUT)
_NUMBER: ParamType = (VT_BYREF | VT_R8, OUT)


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
    each kind of object. ``out`` is the number of double out parameters of a method without others;
    ``types`` gives the parameters of any other method that has out parameters.
    """

    def __init__(self, name: str, out: int = 0, types: tuple[ParamType, ...] = ()) -> None:
        self.name = name
        self.out = out
        self.types = types
        self._dispid: int | None = None

    def __call__(self, obj: Any, *args: Any) -> Any:
        ole = getattr(obj, "_oleobj_", obj)
        if getattr(ole, "InvokeTypes", None) is None:  # a stand-in of a test
            value = getattr(obj, self.name)
            return value(*args) if callable(value) else value
        if self._dispid is None:
            self._dispid = ole.GetIDsOfNames(0, self.name)
        types = self.types or (_NUMBER,) * self.out
        if types:
            return ole.InvokeTypes(self._dispid, 0, _DISPATCH_METHOD, (VT_VOID, 0), types, *args)
        return ole.Invoke(self._dispid, 0, _DISPATCH_METHOD | _DISPATCH_PROPERTYGET, True, *args)


class Quick:
    """A COM object whose members are read without its type library, and so are what they give.

    A late-bound proxy reads the type library anew for every object it meets: 4 to 8 ms a member
    on Solid Edge 2026, against 1 ms here. Only the methods in ``_METHODS`` can be called.
    """

    _METHODS: dict[str, tuple[ParamType, ...]] = {
        "Item": (),
        "Faces": (),
        "GetMatrix": (FILLED,),
        "GetCylinderData": (FILLED, FILLED, _NUMBER),
    }

    def __init__(self, ole: Any) -> None:
        self._oleobj_ = ole

    def __getattr__(self, name: str) -> Any:
        if name in self._METHODS:
            return functools.partial(self._read, name)
        return self._read(name)

    def _read(self, name: str, *args: Any) -> Any:
        found = Member(name, types=self._METHODS.get(name, ()))(self, *args)
        return quick(found)


def quick(found: Any) -> Any:
    """``found`` as a ``Quick`` when it is a bare COM object, else as it is."""
    return found if getattr(found, "InvokeTypes", None) is None else Quick(found)
