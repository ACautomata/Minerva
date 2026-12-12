import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from hashlib import sha256
from typing import Any

from minerva.application.snapshot.model import Snapshot, SnapshotError, SourceFile

LEAN_SUFFIX = ".lean"
IMPORT_LINE = re.compile(r"^\s*import\s+(\S+)\s*$")
SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


class SnapshotParser:
    """Validate a manifest and derive its Lean modules.

    Roots may be module names (``Foo.Bar``) or source paths (``foo/Bar.lean``).
    Omitting ``roots`` infers every module that no other snapshot file imports.
    """

    def parse(self, arguments: Mapping[str, Any], roots: Sequence[str] | None) -> Snapshot:
        entries = arguments.get("files") if isinstance(arguments, Mapping) else None
        if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
            raise SnapshotError("missing_digest", "snapshot must provide a files list")

        files: list[SourceFile] = []
        seen: set[str] = set()
        for entry in entries:
            files.append(self._parse_entry(entry, seen))

        return Snapshot(files=tuple(files), roots=self._resolve_roots(roots, files))

    def with_content(self, source: SourceFile, content: str) -> SourceFile:
        """Attach bytes fetched from the content store and parse their imports."""
        return replace(source, content=content, imports=self._parse_imports(content))

    def _parse_entry(self, entry: Any, seen: set[str]) -> SourceFile:
        if not isinstance(entry, Mapping):
            raise SnapshotError("missing_digest", "each snapshot file must be an object")

        path = entry.get("path")
        if not isinstance(path, str) or not path:
            raise SnapshotError("path_invalid", "each snapshot file needs a non-empty path")
        self._validate_path(path)
        if path in seen:
            raise SnapshotError("duplicate_path", f"duplicate snapshot path {path!r}")
        seen.add(path)

        content = entry.get("content")
        declared_digest = entry.get("sha256")
        digest = self._resolve_digest(path, content, declared_digest)

        return SourceFile(
            path=path,
            module=path[: -len(LEAN_SUFFIX)].replace("/", "."),
            content=content if isinstance(content, str) else None,
            digest=digest,
            imports=self._parse_imports(content) if isinstance(content, str) else (),
        )

    def _resolve_digest(self, path: str, content: Any, declared_digest: Any) -> str:
        if content is None:
            if not isinstance(declared_digest, str) or not declared_digest:
                raise SnapshotError(
                    "missing_digest",
                    f"file {path!r} needs inline content or a sha256 digest",
                )
            digest = declared_digest.lower()
            if not SHA256_HEX.match(digest):
                raise SnapshotError(
                    "missing_digest",
                    f"file {path!r} must give a sha256 digest of 64 hex characters",
                )
            return digest

        if not isinstance(content, str):
            raise SnapshotError("missing_digest", f"file {path!r} has non-text content")

        digest = sha256(content.encode("utf-8")).hexdigest()
        if declared_digest is not None and (
            not isinstance(declared_digest, str) or declared_digest.lower() != digest
        ):
            raise SnapshotError(
                "digest_mismatch",
                f"file {path!r} does not match its sha256 digest",
            )
        return digest

    def _validate_path(self, path: str) -> None:
        if "\\" in path:
            raise SnapshotError("path_invalid", f"{path!r} must use '/' separators")
        if path.startswith("/") or (len(path) > 1 and path[1] == ":"):
            raise SnapshotError("path_invalid", f"{path!r} must be a relative path")
        if not path.endswith(LEAN_SUFFIX):
            raise SnapshotError("path_invalid", f"{path!r} must end in {LEAN_SUFFIX!r}")

        segments = path.split("/")
        if any(segment in ("", ".", "..") for segment in segments):
            raise SnapshotError("path_invalid", f"{path!r} is not a normalized path")

        stem_segments = path[: -len(LEAN_SUFFIX)].split("/")
        if any(not segment for segment in stem_segments):
            raise SnapshotError("path_invalid", f"{path!r} has an empty module name")

    def _parse_imports(self, content: str) -> tuple[str, ...]:
        imports: list[str] = []
        for line in content.splitlines():
            match = IMPORT_LINE.match(line)
            if match is not None:
                imports.append(match.group(1))
        return tuple(dict.fromkeys(imports))

    def _resolve_roots(self, roots: Sequence[str] | None, files: Sequence[SourceFile]) -> tuple[str, ...]:
        if roots is None:
            imported = {name for source in files for name in source.imports}
            return tuple(sorted(source.module for source in files if source.module not in imported))

        modules = {source.module for source in files}
        resolved: list[str] = []
        for root in roots:
            if not isinstance(root, str):
                raise SnapshotError("root_not_found", f"root {root!r} is not a module name")
            module = root[: -len(LEAN_SUFFIX)].replace("/", ".") if root.endswith(LEAN_SUFFIX) else root
            if module not in modules:
                raise SnapshotError(
                    "root_not_found",
                    f"root {root!r} does not name a module in this snapshot",
                )
            if module not in resolved:
                resolved.append(module)
        return tuple(resolved)
