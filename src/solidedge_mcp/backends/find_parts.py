"""Find a part by name at every level of an assembly.

Asked for "the overender shaft", Agent Switch told the user 3 of 3 times that there is no such part
(Solid Edge 2026, 27 Dec 2026). The shaft sits in a subassembly. The list of components names the
top level only, and a "thomson shaft" there looked close enough to stop looking.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from typing import Any

from . import arrange
from .com_thread import call_timeout_seconds

#: Solid Edge 2026 read all 6,067 nodes of a machine with 5,598 parts in 40 to 51 s.
FIND_SECONDS = 120.0
#: The list of components is also read when a model opens, so what it adds has to stay quick.
_INSIDE_SECONDS = 3.0
_MOST_FILES = 20
_MOST_PATHS = 10
_MOST_INSIDE = 40
#: Words a user says around a name.
_AROUND = {"the", "a", "an", "of", "in", "part", "parts", "assembly", "subassembly"}


def _base(file: str) -> str:
    return file.replace("/", "\\").rsplit("\\", 1)[-1]


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", re.sub(r"\.(par|psm|asm)\b", "", text.lower()))


def _has(word: str, name: str) -> bool:
    """Is the word in the name? "rails" finds "rail" too."""
    return word in name or (len(word) > 3 and word.endswith("s") and word[:-1] in name)


def _until_time(walk: Iterator[tuple[tuple[int, ...], str]]) -> tuple[list[Any], bool]:
    """What the walk gave, and whether it came to its end."""
    found = []
    try:
        for each in walk:
            found.append(each)
    except ValueError:
        return found, False
    return found, True


def _seconds() -> float:
    """How long to read. Less than one call may take: what was found by then must still be told."""
    limit = call_timeout_seconds()
    return FIND_SECONDS if limit is None else min(FIND_SECONDS, 0.9 * limit)


def copies(doc: Any) -> dict[str, Any]:
    """How often each part file is placed, at every level, most first."""
    seconds = _seconds()
    every, complete = _until_time(arrange._every(doc, seconds))
    placed = Counter(file for _, file in every if not arrange.is_assembly(file))
    reply: dict[str, Any] = {}
    if not complete:
        reply["note"] = (
            f"Only {len(every)} parts and subassemblies were read in {seconds:g} s; there are "
            "more. Say that these counts are not complete: another part may be placed more often."
        )
    return {
        **reply,
        "parts": [{"file": _base(f), "placed": n} for f, n in placed.most_common(_MOST_FILES)],
        "part_files": len(placed),
        "parts_placed": sum(placed.values()),
        "complete": complete,
        **arrange.suppressed_names(doc),
    }


def find(doc: Any, name: str) -> dict[str, Any]:
    """The files whose name holds all words of ``name``, with every place in the assembly."""
    said = _words(name)
    wanted = [word for word in said if word not in _AROUND] or said
    if not wanted:
        return {"error": "Give name: the part's name, or some words of it."}
    seconds = _seconds()
    every, complete = _until_time(arrange._every(doc, seconds))
    places: dict[str, list[tuple[int, ...]]] = {}
    for path, file in every:
        places.setdefault(file, []).append(path)
    fits = {
        file: sum(_has(word, " ".join(_words(_base(file)))) for word in wanted) for file in places
    }
    full = [file for file in places if fits[file] == len(wanted)]
    full.sort(key=lambda file: len(_words(_base(file))))
    near = sorted((file for file in places if 0 < fits[file] < len(wanted)), key=lambda f: -fits[f])
    files = {path: file for path, file in every}

    def tell(file: str) -> dict[str, Any]:
        paths = places[file]
        above = dict.fromkeys(_base(files[path[:-1]]) for path in paths if len(path) > 1)
        return {
            "file": _base(file),
            "file_path": file,
            "placed": len(paths),
            "paths": [list(path) for path in paths[:_MOST_PATHS]],
            **({"inside": list(above)[:_MOST_PATHS]} if above else {}),
        }

    reply: dict[str, Any] = {}
    if not complete:
        reply["note"] = (
            f"Only {len(every)} parts and subassemblies were read in {seconds:g} s; there are "
            "more. Do not say that a part is not here: say that you did not find it yet."
        )
    elif not full:
        reply["note"] = "No part or subassembly has this name, at any level of the assembly."
    elif len(full) > 1:
        reply["note"] = (
            f"{len(full)} files have this name. When the user may mean another one, name them and "
            "ask which."
        )
    reply |= {"matches": [tell(file) for file in full[:_MOST_FILES]], "match_count": len(full)}
    if not full:
        reply["closest"] = [_base(file) for file in near[:_MOST_FILES]]
    return {
        **reply,
        "searched": len(every),
        "complete": complete,
        **arrange.suppressed_names(doc),
    }


def inside(doc: Any) -> dict[str, Any]:
    """For the list of components: what the subassemblies at the top level hold."""
    held: dict[str, dict[str, int]] = {}
    until = arrange.stop_at(_INSIDE_SECONDS)
    complete = True
    for at in range(int(doc.Occurrences.Count)):
        item = doc.Occurrences.Item(at + 1)
        file = arrange._file(item, 1)
        if not arrange.is_assembly(file) or _base(file) in held:
            continue
        below, complete = _until_time(arrange._below(item, (at,), until))
        names = [_base(each) for _, each in below if not arrange.is_assembly(each)]
        held[_base(file)] = {name: names.count(name) for name in names}
        if not complete:
            break
    if not held:
        return {}
    note = (
        "Top level only. Before you say that a part is not here, or take one with a similar name: "
        "property find, with the user's words as name. It looks at every level."
    )
    if not complete:
        return {"note": f"{note} The subassemblies hold too many parts to name here."}
    if sum(map(len, held.values())) > _MOST_INSIDE:
        return {"note": note, "parts_inside": {k: sum(v.values()) for k, v in held.items()}}
    return {"note": note, "parts_inside": {k: list(v) for k, v in held.items()}}
