"""The colour of a part, read from a STEP copy of it.

A part that came from SolidWorks shows in colour in Solid Edge, yet none of
the style calls gives that colour: ``Occurrence.FaceStyle``,
``GetFaceStyle2(True)``, ``Body.Style`` and every ``Face.Style`` answer None,
and ``PartDocument.GetBaseStyle(0)`` answers the same 'Model Default' grey for
every file (probed on Solid Edge 2026 with the 30 part files of a SolidWorks
sample, 20 Dec 2026). The STEP file Solid Edge writes for the part does carry
it, as ``COLOUR_RGB`` reached from a ``STYLED_ITEM``, and those colours match
the screen.

A viewer that shows one colour per part needs one answer per file: the colour
that covers most faces. Solid Edge 2026 writes AP214 with one ``STYLED_ITEM``
on the solid (a ``MANIFOLD_SOLID_BREP``, or a ``BREP_WITH_VOIDS``) and one
``OVER_RIDING_STYLED_ITEM('', (#style), #item, #the_solids_styled_item)`` per
face that has a colour of its own: the SolidWorks sample's cylinder has 40
faces, an orange solid and 40 over-riding items, 36 of another orange and 4
blue-grey, and shows orange on screen. So an over-riding item, or a styled
item on a face, colours that one face; a styled item on anything else colours
every face with no colour of its own.
"""

from __future__ import annotations

import re

#: One simple entity: ``#12 = NAME(arguments);``. A complex one, ``#12 = (A() B());``, has no name.
_ENTITY = re.compile(r"#(\d+)\s*=\s*([A-Z0-9_]*)\s*\((.*?)\)\s*;", re.DOTALL)
_REF = re.compile(r"#(\d+)")
_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_FACES = ("ADVANCED_FACE", "FACE_SURFACE")
_STYLED = ("STYLED_ITEM", "OVER_RIDING_STYLED_ITEM")
#: A style reaches its colour in about six steps; more means a loop or something else.
_DEPTH = 10


def step_colour(text: str) -> list[float] | None:
    """The colour covering most faces of the part in this STEP text, 0-1 each, or None."""
    entities: dict[int, tuple[str, str]] = {
        int(found.group(1)): (found.group(2), found.group(3)) for found in _ENTITY.finditer(text)
    }
    colours: dict[int, list[float]] = {}
    for number, (name, arguments) in entities.items():
        if name == "COLOUR_RGB":
            # After the name text: red, green, blue.
            values = _NUMBER.findall(arguments.rsplit("'", 1)[-1])
            if len(values) >= 3:
                colours[number] = [round(min(max(float(v), 0.0), 1.0), 4) for v in values[:3]]
    if not colours:
        return None

    def colour_from(start: list[int]) -> list[float] | None:
        seen: set[int] = set()
        layer = start
        for _ in range(_DEPTH):
            following: list[int] = []
            for number in layer:
                if number in colours:
                    return colours[number]
                if number in seen or number not in entities:
                    continue
                seen.add(number)
                following += [int(ref) for ref in _REF.findall(entities[number][1])]
            layer = following
        return None

    face_total = sum(1 for name, _ in entities.values() if name in _FACES)
    face_colours: dict[int, tuple[float, ...]] = {}
    whole: tuple[float, ...] | None = None
    for name, arguments in entities.values():
        if name not in _STYLED:
            continue
        # ('', (#style, ...), #item [, #over_ridden]): styles in the brackets, then the item.
        opened = arguments.find("(")
        closed = arguments.find(")", opened)
        if opened < 0 or closed < 0:
            continue
        item = _REF.search(arguments, closed)
        colour = colour_from([int(ref) for ref in _REF.findall(arguments[opened:closed])])
        if colour is None or item is None:
            continue
        target = int(item.group(1))
        if name == "OVER_RIDING_STYLED_ITEM" or entities.get(target, ("", ""))[0] in _FACES:
            face_colours[target] = tuple(colour)
        elif whole is None:
            whole = tuple(colour)

    counts: dict[tuple[float, ...], int] = {}
    if whole is not None:
        # At least one, so a file with no face entity of a kind known here still gets its colour.
        counts[whole] = max(face_total - len(face_colours), 1)
    for colour_of_face in face_colours.values():
        counts[colour_of_face] = counts.get(colour_of_face, 0) + 1
    if not counts:
        return None
    best = max(counts.items(), key=lambda entry: entry[1])[0]
    return list(best)
