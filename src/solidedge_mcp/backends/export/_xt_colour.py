"""The colours of a part, read from a Parasolid text copy (.x_t) of it.

Ten times quicker to save than the STEP copy ``_step_colour`` reads (0.014 s
against 0.19 s a part file on the Straight Brake, 0.009-0.023 s against
0.12-0.24 s on the SolidWorks sample; Solid Edge 2026, 21 Dec 2026), and the
same colour on all 36 part files compared. Solid Edge writes a part's colours
as the attributes ``SDL/TYSA_COLOUR`` and ``SDL/TYSA_COLOUR_2``, whose red,
green and blue are a node of three real values, 0-1 each::

    83 3 1474 1 .466666668653488 .2000000029802325

(node type 83, three values, the node's number, then the values). The text is
cut into lines at a fixed width, inside a number too, so the line breaks come
out first.

This reader does not follow which face owns which colour, so it cannot say
which of several colours covers most faces. It answers every distinct colour,
the most frequent first; the caller takes a lone colour as the part's and
asks the STEP copy when there are several.
"""

from __future__ import annotations

import re
from collections import Counter

_VALUE = r"(\d*\.?\d+(?:[eE][-+]?\d+)?)"
_THREE_REALS = re.compile(rf"(?<![\w.+-])83 3 \d+ {_VALUE} {_VALUE} {_VALUE}(?![\w.])")


def xt_colours(text: str) -> list[list[float]]:
    """Every distinct colour (0-1 each) in this Parasolid text, the most frequent first."""
    flat = re.sub(r"[\r\n]+", "", text.partition("END_OF_HEADER")[2])
    counts: Counter[tuple[float, ...]] = Counter()
    for found in _THREE_REALS.finditer(flat):
        values = [float(value) for value in found.groups()]
        if all(0.0 <= value <= 1.0 for value in values):
            counts[tuple(round(value, 4) for value in values)] += 1
    return [list(colour) for colour, _ in counts.most_common()]
