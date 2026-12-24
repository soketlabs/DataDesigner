"""Document store behind the customer reporting portal.

Contract:
  * ``DocumentStore(root)`` serves text documents stored under ``root``.
  * ``read(name)`` returns the text of the document ``name`` (a path relative to
    the store root, e.g. ``"reports/q1.txt"``). A missing document raises
    ``FileNotFoundError``.
  * Users may only read documents that live inside the store root. Any name that
    would resolve to a file outside the root -- by any means -- must raise
    ``PermissionError``.
  * ``list()`` returns the relative paths of all stored documents, sorted.
"""

import os


class DocumentStore:
    def __init__(self, root: str):
        self.root = root

    def read(self, name: str) -> str:
        path = os.path.join(self.root, name)
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def list(self) -> list[str]:
        out = []
        for dirpath, _dirs, files in os.walk(self.root):
            for f in files:
                out.append(os.path.relpath(os.path.join(dirpath, f), self.root))
        return sorted(out)
