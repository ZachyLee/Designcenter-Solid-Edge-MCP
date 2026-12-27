"""How the active part sits turned in the assembly that is open beside it.

The faces of a part are listed in the axes of the part itself, but a user speaks of the machine:
"longer at the bottom". In 14 of 15 trial chats the lowest z of an upside down bracket was taken
for its bottom, and the wrong end was moved first (Solid Edge 2026, 27 Dec 2026).
"""

from __future__ import annotations

import math
import os
from typing import Any

from . import arrange
from .comutil import com_get, document_name, document_path
from .gaps import _chain

#: How long one look for the part may take: 96 placed parts took 0.8 s.
_SECONDS = 5.0
_MOST_PATHS = 10
#: The words on the view cube of Solid Edge.
_WORDS = (("RIGHT (+X)", "LEFT (-X)"), ("BACK (+Y)", "FRONT (-Y)"), ("TOP (+Z)", "BOTTOM (-Z)"))
_STRAIGHT = tuple(words[0] for words in _WORDS)


def word(way: list[float]) -> str:
    """The side of the view cube nearest to ``way``, and how far off when it is not straight."""
    most = max(range(3), key=lambda k: abs(way[k]))
    name = _WORDS[most][way[most] < 0]
    off = math.degrees(math.acos(min(1.0, abs(way[most]) / math.hypot(*way))))
    return name if off < 0.05 else f"{name}, {off:.1f} degrees off"


def _placed(app: Any, part: Any) -> tuple[Any, list[tuple[int, ...]]] | None:
    """The outermost open assembly that holds ``part``, and the paths to it."""
    documents = com_get(app, "Documents")
    count = com_get(documents, "Count", 0)
    found: list[tuple[Any, list[tuple[int, ...]]]] = []
    inside: set[str] = set()
    for at in range(count if type(count) is int else 0):
        doc = documents.Item(at + 1)
        if not document_path(doc).lower().endswith(".asm"):
            continue
        every = [(path, _key(file)) for path, file in arrange._every(doc, _SECONDS)]
        inside.update(file for _, file in every)
        paths = [path for path, file in every if file == _key(document_path(part))]
        if paths:
            found.append((doc, paths))
    outermost = [each for each in found if _key(document_path(each[0])) not in inside]
    return next(iter(outermost), None)


def _key(file: str) -> str:
    return os.path.normcase(os.path.normpath(file))


class Turn:
    """What a reply about the faces of ``part`` has to say about its place in the assembly."""

    def __init__(self, part: Any) -> None:
        self.reply: dict[str, Any] = {}
        self._matrix: list[float] | None = None
        try:
            placed = _placed(com_get(part, "Application"), part)
        except Exception:
            self.reply = {
                "note": "It was not found out whether this part sits turned in the open assembly. "
                "Compare query_component, property bounding_box, before you choose a face."
            }
            return
        if placed:
            self._say(*placed)

    def _say(self, assembly: Any, paths: list[tuple[int, ...]]) -> None:
        places: dict[tuple[str, ...], list[tuple[int, ...]]] = {}
        for path in paths:
            matrix = arrange._matrix(_chain(assembly, list(path))[-1])
            # Row k of the matrix is axis k of the part, seen in the assembly.
            places.setdefault(tuple(word(matrix[k : k + 3]) for k in (0, 4, 8)), []).append(path)
        if list(places) == [_STRAIGHT]:
            return
        if len(places) == 1:
            self._matrix = matrix
        name = document_name(assembly)
        self.reply = {
            "turned_in": name,
            "places": [
                {
                    "count": len(where),
                    "paths": [list(path) for path in where[:_MOST_PATHS]],
                    "axes": [
                        f"+{axis} of the part is {way}"
                        for axis, way in zip("XYZ", ways, strict=True)
                    ],
                }
                for ways, where in places.items()
            ],
            "note": f"This part sits turned in {name}. The user speaks of the directions there, "
            "but min, max, normal and every direction you give are in the axes of the part. "
            + (
                "side is where a flat face looks in the assembly. Choose the face by side and "
                "axes: the lowest z need not be the bottom."
                if self._matrix
                else "It is placed more than once, turned in different ways: choose the face for "
                "the place the user means, and tell the user where the change goes at the others."
            ),
        }

    def side(self, normal: Any) -> dict[str, str]:
        """Which way a flat face with this normal looks in the assembly."""
        if not self._matrix:
            return {}
        m = self._matrix
        return {"side": word([sum(normal[k] * m[4 * k + at] for k in range(3)) for at in range(3)])}
