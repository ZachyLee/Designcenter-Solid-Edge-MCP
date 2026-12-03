"""What unit a variable's or a dimension's ``Value`` is in.

Solid Edge hands every value back in its database unit: metres for a
distance, radians for an angle, and so on. The number alone does not say
which, so each reply that carries a ``value`` also carries ``units`` (and
``value_degrees`` for an angle). The tool boundary reads ``units`` to convert
a distance, area or volume to millimetres.
"""

from __future__ import annotations

import math
from typing import Any

from .comutil import com_get
from .constants import UnitTypeConstants

# framewrk.tlb > UnitTypeConstants, the values Variable.UnitsType reports.
UNIT_TYPE_NAMES: dict[int, str] = {
    UnitTypeConstants.igUnitDistance: "distance",
    UnitTypeConstants.igUnitAngle: "angle",
    UnitTypeConstants.igUnitMass: "mass",
    UnitTypeConstants.igUnitArea: "area",
    UnitTypeConstants.igUnitDensity: "density",
    UnitTypeConstants.igUnitVolume: "volume",
    UnitTypeConstants.igUnitScalar: "scalar",
}

#: Unit types whose value is a power of a length.
LENGTH_POWER: dict[int, int] = {
    UnitTypeConstants.igUnitDistance: 1,
    UnitTypeConstants.igUnitArea: 2,
    UnitTypeConstants.igUnitVolume: 3,
}

# framewrk.tlb > DimTypeConstants: the dimension types that measure an angle.
# Every other type (linear, radial, diameter, arc length, coordinate, chamfer,
# curve length) measures a length.
_ANGULAR_DIMENSION_TYPES = frozenset({3, 7, 11})  # Angular, ArcAngle, AngularCoordinate
_KNOWN_DIMENSION_TYPES = frozenset(range(1, 13))


def _with_degrees(out: dict[str, Any], obj: Any) -> dict[str, Any]:
    value = com_get(obj, "Value")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        out["value_degrees"] = math.degrees(value)
    return out


def units_of(var: Any) -> dict[str, Any]:
    """The units fields of a variable: ``units`` and, for an angle, ``value_degrees``.

    ``Variable.Units`` is a member of nothing, so the read of it that this
    replaces was suppressed on every variable and no units were ever
    reported. ``UnitsType`` is the real property. Verified on Solid Edge
    2026: a revolve's angle reports igUnitAngle and holds radians, so the
    degrees are added beside the raw value.
    """
    out: dict[str, Any] = {}
    units_type = com_get(var, "UnitsType")
    if type(units_type) is not int:
        return out
    out["units_type"] = units_type
    out["units"] = UNIT_TYPE_NAMES.get(units_type, f"unit_type_{units_type}")
    if units_type == UnitTypeConstants.igUnitAngle:
        _with_degrees(out, var)
    return out


def dimension_units(dim: Any) -> dict[str, Any]:
    """The units fields of a Dimension object.

    ``UnitsType`` is used where the object has it (a model dimension read
    through the variable table does). A drawing dimension is classified by its
    ``DimensionType`` instead: angular types hold radians, the rest a length.
    Nothing is returned when neither can be read, and the value stays as
    Solid Edge gave it.
    """
    out = units_of(dim)
    if out:
        return out
    dimension_type = com_get(dim, "DimensionType")
    if type(dimension_type) is not int or dimension_type not in _KNOWN_DIMENSION_TYPES:
        return {}
    if dimension_type in _ANGULAR_DIMENSION_TYPES:
        return _with_degrees({"units": "angle"}, dim)
    return {"units": "distance"}
