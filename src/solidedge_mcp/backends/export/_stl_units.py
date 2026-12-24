"""Make an exported STL file millimetres.

An STL file carries no unit. Solid Edge writes it in whatever its STL export
options say, which is inches on a default installation, and a slicer reads the
numbers as millimetres: the part arrives 25.4 times too small. The export
options live in a dialog, not in the automation API, so instead of trusting a
setting this compares the file with the model: the solid's bounding box (or
an assembly's, from its components) is known in metres, and the ratio between
it and the mesh's extents says which unit the file is in. A file that is not
millimetres is rescaled in place.
"""

from __future__ import annotations

import os
import re
import struct
import sys
import time
from array import array
from typing import Any

Box = tuple[tuple[float, float, float], tuple[float, float, float]]

#: File units per metre, for the units Solid Edge can export an STL in.
_UNITS_PER_METRE: dict[str, float] = {
    "mm": 1000.0,
    "cm": 100.0,
    "m": 1.0,
    "inch": 1.0 / 0.0254,
    "ft": 1.0 / 0.3048,
}
#: How far the mesh may sit from the model along the model's largest axis, as
#: a fraction of it. The candidate units differ by a factor of 2.5 or more.
_TOLERANCE = 0.1

_HEADER = 80
_TRIANGLE = struct.Struct("<12fH")
_VERTEX_LINE = re.compile(rb"^(\s*vertex\s+)(\S+)\s+(\S+)\s+(\S+)(\s*)$", re.IGNORECASE)


def _binary_triangle_count(data: bytes) -> int | None:
    """Triangle count if ``data`` is a binary STL, else None."""
    if len(data) < _HEADER + 4:
        return None
    (count,) = struct.unpack_from("<I", data, _HEADER)
    if _HEADER + 4 + count * _TRIANGLE.size != len(data):
        return None
    return int(count)


def _extents(points: Any) -> Box | None:
    low = [float("inf")] * 3
    high = [float("-inf")] * 3
    seen = False
    for x, y, z in points:
        seen = True
        for axis, value in enumerate((x, y, z)):
            low[axis] = min(low[axis], value)
            high[axis] = max(high[axis], value)
    if not seen:
        return None
    return (low[0], low[1], low[2]), (high[0], high[1], high[2])


def _ascii_points(data: bytes) -> Any:
    for line in data.splitlines():
        match = _VERTEX_LINE.match(line)
        if match:
            yield float(match.group(2)), float(match.group(3)), float(match.group(4))


def _binary_corners(data: bytes, count: int) -> array[float]:
    """The 9 corner floats of every triangle, in one flat array.

    Slicing and ``array`` keep the work in C: a per-triangle ``struct`` loop
    took over a minute on a 4.3 million triangle assembly on the laptop.
    """
    start = _HEADER + 4 + 12
    corners = array("f")
    corners.frombytes(
        b"".join(
            data[at : at + 36]
            for at in range(start, start + count * _TRIANGLE.size, _TRIANGLE.size)
        )
    )
    if sys.byteorder != "little":
        corners.byteswap()
    return corners


def stl_extents(path: str) -> Box | None:
    """Bounding box of the mesh in ``path``, in the file's own unit."""
    with open(path, "rb") as handle:
        data = handle.read()
    count = _binary_triangle_count(data)
    if count is not None:
        if count == 0:
            return None
        corners = _binary_corners(data, count)
        low = tuple(float(min(corners[axis::3])) for axis in range(3))
        high = tuple(float(max(corners[axis::3])) for axis in range(3))
        return (low[0], low[1], low[2]), (high[0], high[1], high[2])
    return _extents(_ascii_points(data))


def _replace(source: str, target: str) -> None:
    """``os.replace``, tried again for 3 s while Windows says the file is in use.

    Right after Solid Edge writes a file another program can hold it for a
    moment. Seen for 5 of about 2,200 parts (laptop, 24 Dec 2026), each free
    again 0.1 s later; one refusal ended the export of the whole assembly.
    """
    for _ in range(30):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            time.sleep(0.1)
    os.replace(source, target)


def rescale_stl(path: str, factor: float) -> None:
    """Multiply every vertex in ``path`` by ``factor``; normals are untouched."""
    with open(path, "rb") as handle:
        data = handle.read()
    count = _binary_triangle_count(data)
    if count is not None:
        scaled = array("f", map(factor.__mul__, _binary_corners(data, count)))
        if sys.byteorder != "little":
            scaled.byteswap()
        corners = scaled.tobytes()
        size = _TRIANGLE.size
        # Each record again: its normal, the scaled corners, its attribute.
        payload = data[: _HEADER + 4] + b"".join(
            data[at : at + 12] + corners[t * 36 : t * 36 + 36] + data[at + 48 : at + 50]
            for t, at in enumerate(range(_HEADER + 4, _HEADER + 4 + count * size, size))
        )
    else:
        lines = []
        for line in data.split(b"\n"):
            match = _VERTEX_LINE.match(line.rstrip(b"\r"))
            if match:
                ending = b"\r" if line.endswith(b"\r") else b""
                numbers = " ".join(repr(float(match.group(i)) * factor) for i in (2, 3, 4)).encode(
                    "ascii"
                )
                line = match.group(1) + numbers + ending
            lines.append(line)
        payload = b"\n".join(lines)
    temporary = path + ".mm.tmp"
    with open(temporary, "wb") as handle:
        handle.write(payload)
    _replace(temporary, path)


def detect_unit(mesh: Box, solid_metres: Box) -> str | None:
    """The unit ``mesh`` is in, given the same model's box in metres, or None.

    Only the model's largest axis is compared. An assembly's box can hold
    things the mesh leaves out on a smaller axis: on the Straight Brake sample
    (Solid Edge 2026) the mesh matched in X and Y within 0.2 % but was 15 %
    short in Z.
    """
    mesh_size = [mesh[1][axis] - mesh[0][axis] for axis in range(3)]
    solid_size = [solid_metres[1][axis] - solid_metres[0][axis] for axis in range(3)]
    largest = max(solid_size)
    if largest <= 0:
        return None
    axis = solid_size.index(largest)
    for unit, per_metre in _UNITS_PER_METRE.items():
        if abs(mesh_size[axis] - largest * per_metre) <= _TOLERANCE * largest * per_metre:
            return unit
    return None


def stl_to_millimetres(path: str, solid_metres: Box | None) -> dict[str, Any]:
    """Ensure the STL at ``path`` is in millimetres; say what was found and done.

    Returns ``{"units": "mm"}``, with ``rescaled_from`` when the file had to
    be converted. When the unit cannot be established (no solid to compare
    with, as in an assembly, or a mesh that matches no unit) the file is left
    as written and the reply says ``units: "unverified"`` with the reason.
    """
    if solid_metres is None:
        return {
            "units": "unverified",
            "units_warning": (
                "No model box to compare the mesh with, so the file's unit was not "
                "checked: Solid Edge writes STL in the unit of its STL export options."
            ),
        }
    try:
        mesh = stl_extents(path)
    except (OSError, ValueError, struct.error) as exc:
        return {"units": "unverified", "units_warning": f"The STL could not be read back: {exc}"}
    unit = detect_unit(mesh, solid_metres) if mesh is not None else None
    if unit is None:
        return {
            "units": "unverified",
            "units_warning": (
                "The mesh matches the solid's size in no known unit, so it was left as written."
            ),
        }
    if unit == "mm":
        return {"units": "mm"}
    rescale_stl(path, _UNITS_PER_METRE["mm"] / _UNITS_PER_METRE[unit])
    return {"units": "mm", "rescaled_from": unit}
