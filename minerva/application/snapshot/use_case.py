import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from hashlib import sha256
from typing import Any

from minerva.application.environment.model import Limits
from minerva.application.error import DomainError
from minerva.application.snapshot.model import Snapshot, SourceFile

LEAN_SUFFIX = ".lean"
IMPORT_LINE = re.compile(r"^\s*import\b(.*)$")
LINE_COMMENT = "--"
SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


class SnapshotParser:
    """Validate a manifest and derive its Lean modules.

    Roots may be module names (``Foo.Bar``) or source paths (``foo/Bar.lean``).
    Omitting ``roots`` defers inference until :meth:`resolve` is called, after
    every file's content (and therefore its imports) is known.

    Every snapshot encoding -- inline files or a decoded archive -- reaches the
    snapshot through this parser, so the file-count and source-byte limits are
    enforced here once rather than by each caller.
    """

    def __init__(self, limits: Limits) -> None:
        self._limits = limits

    def parse(self, arguments: Mapping[str, Any], roots: Sequence[str] | None) -> Snapshot:
        entries = arguments.get("files") if isinstance(arguments, Mapping) else None
        if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
            raise DomainError("missing_digest", "snapshot must provide a files list")
        if len(entries) > self._limits.max_files:
            raise DomainError(
                "too_many_files",
                f"snapshot holds {len(entries)} files, more than the limit of "
                f"{self._limits.max_files}",
            )

        files: list[SourceFile] = []
        seen: set[str] = set()
        source_bytes = 0
        for entry in entries:
            source = self._parse_entry(entry, seen)
            if source.content is not None:
                source_bytes += len(source.content.encode("utf-8"))
                if source_bytes > self._limits.max_source_bytes:
                    raise DomainError(
                        "input_too_large",
                        f"snapshot exceeds {self._limits.max_source_bytes} source bytes",
                    )
            files.append(source)

        explicit_roots = (
            None if roots is None else self._explicit_roots(roots, files)
        )
        return Snapshot(files=tuple(files), roots=explicit_roots)

    def with_content(self, source: SourceFile, content: str) -> SourceFile:
        """Attach bytes fetched from the content store and parse their imports."""
        return replace(source, content=content, imports=self._parse_imports(content))

    def resolve(self, snapshot: Snapshot) -> Snapshot:
        """Settle inferred roots and enforce the byte limit on the whole snapshot.

        Content may have arrived across several upload rounds, each of which fit
        the limit on its own; the sum is only known here, once every digest has
        been resolved.
        """
        source_bytes = sum(
            len(source.content.encode("utf-8"))
            for source in snapshot.files
            if source.content is not None
        )
        if source_bytes > self._limits.max_source_bytes:
            raise DomainError(
                "input_too_large",
                f"snapshot exceeds {self._limits.max_source_bytes} source bytes",
            )
        if snapshot.roots is not None:
            return snapshot
        imported = {name for source in snapshot.files for name in source.imports}
        roots = tuple(
            sorted(source.module for source in snapshot.files if source.module not in imported)
        )
        return replace(snapshot, roots=roots)

    def _parse_entry(self, entry: Any, seen: set[str]) -> SourceFile:
        if not isinstance(entry, Mapping):
            raise DomainError("missing_digest", "each snapshot file must be an object")

        path = entry.get("path")
        if not isinstance(path, str) or not path:
            raise DomainError("path_invalid", "each snapshot file needs a non-empty path")
        self._validate_path(path)
        if path in seen:
            raise DomainError("duplicate_path", f"duplicate snapshot path {path!r}")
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
                raise DomainError(
                    "missing_digest",
                    f"file {path!r} needs inline content or a sha256 digest",
                )
            digest = declared_digest.lower()
            if not SHA256_HEX.match(digest):
                raise DomainError(
                    "missing_digest",
                    f"file {path!r} must give a sha256 digest of 64 hex characters",
                )
            return digest

        if not isinstance(content, str):
            raise DomainError("missing_digest", f"file {path!r} has non-text content")

        digest = sha256(content.encode("utf-8")).hexdigest()
        if declared_digest is not None and (
            not isinstance(declared_digest, str) or declared_digest.lower() != digest
        ):
            raise DomainError(
                "digest_mismatch",
                f"file {path!r} does not match its sha256 digest",
            )
        return digest

    def _validate_path(self, path: str) -> None:
        if "\\" in path:
            raise DomainError("path_invalid", f"{path!r} must use '/' separators")
        if path.startswith("/") or (len(path) > 1 and path[1] == ":"):
            raise DomainError("path_invalid", f"{path!r} must be a relative path")
        if not path.endswith(LEAN_SUFFIX):
            raise DomainError("path_invalid", f"{path!r} must end in {LEAN_SUFFIX!r}")

        segments = path.split("/")
        if any(segment in ("", ".", "..") for segment in segments):
            raise DomainError("path_invalid", f"{path!r} is not a normalized path")

        stem_segments = path[: -len(LEAN_SUFFIX)].split("/")
        if any(not segment for segment in stem_segments):
            raise DomainError("path_invalid", f"{path!r} has an empty module name")

    def _parse_imports(self, content: str) -> tuple[str, ...]:
        """Every module named by an ``import`` line, comments stripped.

        Lean accepts several modules on one line (``import A B``) and a
        trailing ``--`` comment, so the whole line after the keyword matters.
        """
        imports: list[str] = []
        for line in content.splitlines():
            code = line.split(LINE_COMMENT, 1)[0]
            match = IMPORT_LINE.match(code)
            if match is not None:
                imports.extend(match.group(1).split())
        return tuple(dict.fromkeys(imports))

    def _explicit_roots(
        self, roots: Sequence[str], files: Sequence[SourceFile]
    ) -> tuple[str, ...]:
        modules = {source.module for source in files}
        resolved: list[str] = []
        for root in roots:
            if not isinstance(root, str):
                raise DomainError("root_not_found", f"root {root!r} is not a module name")
            module = root[: -len(LEAN_SUFFIX)].replace("/", ".") if root.endswith(LEAN_SUFFIX) else root
            if module not in modules:
                raise DomainError(
                    "root_not_found",
                    f"root {root!r} does not name a module in this snapshot",
                )
            if module not in resolved:
                resolved.append(module)
        return tuple(resolved)
