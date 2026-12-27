"""A copy of the open part to try an edit on, so that the user's part stays as it is.

Solid Edge's own undo does not see a face move, and an edit makes an ordered part synchronous
for good. So what an edit really does is looked up on a copy that is thrown away.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from .comutil import com_get
from .constants import DocumentTypeConstants

#: Documents.Open: no window.
_NO_WINDOW = 0x8


@contextmanager
def copy_of(doc: Any) -> Iterator[Any]:
    """The part as it is now, unsaved changes too, open without a window; gone afterwards."""
    from .documents import _no_alerts  # here: documents reaches this module through walls

    sheet = com_get(doc, "Type") == DocumentTypeConstants.igSheetMetalDocument
    folder = tempfile.mkdtemp(prefix="solidedge-mcp-")
    copy = None
    try:
        path = os.path.join(folder, "trial.psm" if sheet else "trial.par")
        doc.SaveCopyAs(path)
        with _no_alerts(doc.Application):
            copy = doc.Application.Documents.Open(path, _NO_WINDOW)
        # A face move answers E_FAIL in a document that is not the active one (27 Dec 2026).
        copy.Activate()
        yield copy
    finally:
        try:
            if copy is not None:
                copy.Close(False)
                doc.Activate()
        finally:
            shutil.rmtree(folder, ignore_errors=True)
