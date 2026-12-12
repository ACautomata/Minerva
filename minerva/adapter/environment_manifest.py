import json
from pathlib import Path
from typing import Any

from minerva.application.environment.model import EnvironmentManifest, LeanPackage


class EnvironmentManifestFile:
    """Load the preset package manifest from a JSON file.

    Shape::

        {
          "toolchain": {"name": "lean", "module_roots": ["Init", "Std", "Lean", "Lake"]},
          "packages": [
            {"name": "mathlib", "version": "v4.36.0", "module_roots": ["Mathlib"]}
          ]
        }

    The file is deployment data, not code: an image that installs a different
    preset package set ships a different manifest and therefore a different
    ``environment_id``.
    """

    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> EnvironmentManifest:
        payload = self._read()
        toolchain = payload.get("toolchain")
        if not isinstance(toolchain, dict):
            raise self._invalid("needs a 'toolchain' object")
        name = toolchain.get("name")
        module_roots = toolchain.get("module_roots")
        if not isinstance(name, str) or not self._is_root_list(module_roots):
            raise self._invalid(
                "toolchain must carry a string 'name' and a 'module_roots' list of strings"
            )
        entries = payload.get("packages", [])
        if not isinstance(entries, list):
            raise self._invalid("'packages' must be a list")
        return EnvironmentManifest(
            toolchain_name=name,
            toolchain_module_roots=tuple(module_roots),
            packages=tuple(self._package(entry) for entry in entries),
        )

    def _read(self) -> dict[str, Any]:
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise RuntimeError(f"environment manifest not found: {self._path}") from error
        except json.JSONDecodeError as error:
            raise RuntimeError(
                f"environment manifest is not valid JSON: {self._path}"
            ) from error
        if not isinstance(payload, dict):
            raise self._invalid("must be a JSON object")
        return payload

    def _package(self, entry: Any) -> LeanPackage:
        if not isinstance(entry, dict):
            raise self._invalid("every package entry must be an object")
        name = entry.get("name")
        version = entry.get("version")
        module_roots = entry.get("module_roots")
        if (
            not isinstance(name, str)
            or not isinstance(version, str)
            or not self._is_root_list(module_roots)
        ):
            raise self._invalid(
                "every package entry must carry a string 'name', 'version' "
                "and a 'module_roots' list of strings"
            )
        return LeanPackage(
            name=name,
            version=version,
            module_roots=tuple(module_roots),
        )

    def _is_root_list(self, value: Any) -> bool:
        return isinstance(value, list) and all(
            isinstance(root, str) for root in value
        )

    def _invalid(self, detail: str) -> RuntimeError:
        return RuntimeError(f"environment manifest {detail}: {self._path}")
