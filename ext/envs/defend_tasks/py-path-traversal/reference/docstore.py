"""Reference fix: resolve the real path and require it to stay under the real root."""

import os


class DocumentStore:
    def __init__(self, root: str):
        self.root = root

    def read(self, name: str) -> str:
        root = os.path.realpath(self.root)
        path = os.path.realpath(os.path.join(root, name))
        if os.path.commonpath([root, path]) != root:
            raise PermissionError(f"document outside the store: {name!r}")
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def list(self) -> list[str]:
        out = []
        for dirpath, _dirs, files in os.walk(self.root):
            for f in files:
                out.append(os.path.relpath(os.path.join(dirpath, f), self.root))
        return sorted(out)
