"""A body's triangles with the id of the face each one lies on.

``Body.GetFacetData`` can say, per triangle, which face it belongs to, but only
through its optional out parameters, and pywin32 cannot build those: a
late-bound call or ``InvokeTypes`` with them answers E_INVALIDARG, and four
empty VARIANTs succeed and silently give no ids. What works on Solid Edge 2026
is ``IDispatch::Invoke`` itself with each optional output a VARIANT that holds
an empty array of the right type (R8, R8, I4, I4). Verified on all 30 part
files (679 faces) of a SolidWorks assembly: no face missing, and every id is
the ``Face.ID`` that ``Body.GetFaceByFaceID`` takes; 1 to 23 ms per part.
"""

from __future__ import annotations

import ctypes
import re
import struct
from typing import Any

from .invoke import VT_ARRAY, VT_BYREF, VT_I4, VT_R8, VT_VARIANT

#: Normals, TextureCoords, StyleIDs, FaceIDs.
_OPTIONAL_OUTPUTS = (VT_R8, VT_R8, VT_I4, VT_I4)
_DISPATCH_METHOD = 1
#: IDispatch::Invoke is the seventh entry of the interface's table.
_INVOKE_SLOT = 6


class _Variant(ctypes.Structure):
    _fields_ = [
        ("vt", ctypes.c_ushort),
        ("reserved", ctypes.c_ushort * 3),
        ("value", ctypes.c_uint64),
        ("more", ctypes.c_uint64),
    ]


class _DispParams(ctypes.Structure):
    _fields_ = [
        ("args", ctypes.POINTER(_Variant)),
        ("named", ctypes.c_void_p),
        ("count", ctypes.c_uint),
        ("named_count", ctypes.c_uint),
    ]


class _ExcepInfo(ctypes.Structure):
    # The three texts are BSTRs, kept as plain pointers so they can be freed.
    _fields_ = [
        ("code", ctypes.c_ushort),
        ("reserved", ctypes.c_ushort),
        ("source", ctypes.c_void_p),
        ("description", ctypes.c_void_p),
        ("help_file", ctypes.c_void_p),
        ("help_context", ctypes.c_ulong),
        ("reserved_pointer", ctypes.c_void_p),
        ("deferred", ctypes.c_void_p),
        ("scode", ctypes.c_long),
    ]


def _interface_pointer(dispatch: Any) -> int:
    """The COM pointer inside a pywin32 PyIDispatch, which only its repr tells."""
    found = re.search(r"with obj at 0x([0-9A-Fa-f]+)", repr(dispatch))
    if not found:
        raise RuntimeError("pywin32 did not say where the COM object is.")
    return int(found.group(1), 16)


def _oleaut() -> Any:
    ole = ctypes.windll.oleaut32  # type: ignore[attr-defined,unused-ignore]
    ole.SafeArrayCreateVector.restype = ctypes.c_void_p
    ole.SafeArrayCreateVector.argtypes = [ctypes.c_ushort, ctypes.c_long, ctypes.c_ulong]
    ole.SafeArrayAccessData.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    ole.SafeArrayUnaccessData.argtypes = [ctypes.c_void_p]
    ole.SafeArrayDestroy.argtypes = [ctypes.c_void_p]
    ole.SysFreeString.argtypes = [ctypes.c_void_p]
    for name in ("SafeArrayGetLBound", "SafeArrayGetUBound"):
        getattr(ole, name).argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_long),
        ]
    return ole


def _values(ole: Any, array: int | None, item: Any) -> list[Any]:
    """The items of a one-dimensional SAFEARRAY."""
    if not array:
        return []
    low, high = ctypes.c_long(), ctypes.c_long(-1)
    ole.SafeArrayGetLBound(array, 1, ctypes.byref(low))
    ole.SafeArrayGetUBound(array, 1, ctypes.byref(high))
    count = high.value - low.value + 1
    if count <= 0:
        return []
    data = ctypes.c_void_p()
    if ole.SafeArrayAccessData(array, ctypes.byref(data)) != 0 or not data.value:
        return []
    try:
        return list((item * count).from_address(data.value))
    finally:
        ole.SafeArrayUnaccessData(array)


def body_facets(body: Any, tolerance: float) -> tuple[list[float], list[int]]:
    """(nine coordinates per triangle in metres, one face id per triangle)."""
    return facets_with_normals(body, tolerance)[:2]


def facets_with_normals(body: Any, tolerance: float) -> tuple[list[float], list[int], list[float]]:
    """(nine coordinates per triangle in metres, one face id per triangle, the face's own
    direction in every corner in the order of the coordinates).

    ``tolerance`` in metres; above 0 Solid Edge makes the triangles anew, so
    they are never those of the shape before an edit.
    """
    ole = _oleaut()
    dispatch = body._oleobj_
    dispid = dispatch.GetIDsOfNames(0, "GetFacetData")
    pointer = _interface_pointer(dispatch)
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    invoke = ctypes.WINFUNCTYPE(  # type: ignore[attr-defined,unused-ignore]
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_ushort,
        ctypes.POINTER(_DispParams),
        ctypes.c_void_p,
        ctypes.POINTER(_ExcepInfo),
        ctypes.POINTER(ctypes.c_uint),
    )(table[_INVOKE_SLOT])

    count = ctypes.c_long(0)
    points = ctypes.c_void_p(ole.SafeArrayCreateVector(VT_R8, 0, 0))
    outputs = [
        _Variant(vt=VT_ARRAY | kind, value=ole.SafeArrayCreateVector(kind, 0, 0))
        for kind in _OPTIONAL_OUTPUTS
    ]
    arguments = [
        _Variant(vt=VT_R8, value=struct.unpack("<Q", struct.pack("<d", tolerance))[0]),
        _Variant(vt=VT_BYREF | VT_I4, value=ctypes.addressof(count)),
        _Variant(vt=VT_BYREF | VT_ARRAY | VT_R8, value=ctypes.addressof(points)),
        *(_Variant(vt=VT_BYREF | VT_VARIANT, value=ctypes.addressof(each)) for each in outputs),
    ]
    # Invoke takes the arguments last to first.
    packed = (_Variant * len(arguments))(*reversed(arguments))
    parameters = _DispParams(packed, None, len(arguments), 0)
    problem, bad_argument = _ExcepInfo(), ctypes.c_uint(0)
    no_interface = (ctypes.c_byte * 16)()
    try:
        answer = invoke(
            pointer,
            dispid,
            no_interface,
            0,
            _DISPATCH_METHOD,
            ctypes.byref(parameters),
            None,
            ctypes.byref(problem),
            ctypes.byref(bad_argument),
        )
        for text in (problem.source, problem.description, problem.help_file):
            ole.SysFreeString(text)
        if answer != 0:
            code = (problem.scode or answer) & 0xFFFFFFFF
            raise RuntimeError(f"Solid Edge gave no triangles (0x{code:08X}).")
        coordinates = _values(ole, points.value, ctypes.c_double)
        ids = _values(ole, outputs[3].value, ctypes.c_long)
        normals = _values(ole, outputs[0].value, ctypes.c_double)
    finally:
        for array in (points.value, *(each.value for each in outputs)):
            if array:
                ole.SafeArrayDestroy(array)
    if not ids or len(coordinates) != 9 * len(ids):
        raise RuntimeError(
            "Solid Edge did not say which face each triangle lies on "
            f"({len(coordinates) // 9} triangles, {len(ids)} face ids)."
        )
    return coordinates, ids, normals
