import json
from collections.abc import Mapping, Sequence
from hashlib import sha256

from minerva.application.diagnostics.model import Diagnostic
from minerva.application.cache.model import CachedModule, ModuleKey, ModuleKeys
from minerva.application.cache.repository import OleanCache
from minerva.application.environment.model import Environment
from minerva.application.graph.model import BuildPlan
from minerva.application.snapshot.model import SourceFile


class ComputeModuleKeys:
    """Derive one content-addressed key per planned module.

    The structure mirrors Mathlib's per-module cache: a module is identified by
    its environment, the closure of what it imports, and its own bytes. Direct
    imports are identified recursively -- a snapshot import by its own key, an
    environment import by ``(environment_id, module)`` -- so the closure hash of
    a module transitively pins every module it depends on.

    Keys are computed in the plan's topological order, so every snapshot import
    already has a key when its dependent is reached.
    """

    def compute(self, plan: BuildPlan, environment: Environment) -> ModuleKeys:
        sources = {source.module: source for source in plan.files}
        keys: dict[str, str] = {}
        for source in plan.files:
            closure = self._closure_hash(source.imports, sources, keys, environment)
            material = [environment.environment_id, closure, source.digest]
            keys[source.module] = self._digest(material)
        return ModuleKeys(
            entries=tuple(ModuleKey(module=module, key=keys[module]) for module in keys)
        )

    def _closure_hash(
        self,
        imports: Sequence[str],
        sources: Mapping[str, SourceFile],
        keys: dict[str, str],
        environment: Environment,
    ) -> str:
        identifiers: list[str] = []
        for imported in imports:
            if imported in sources:
                identity = {"kind": "module", "key": keys[imported]}
            else:
                identity = {
                    "kind": "environment",
                    "environment_id": environment.environment_id,
                    "module": imported,
                }
            identifiers.append(self._canonical(identity))
        # Sorting the canonical identifiers makes the closure independent of
        # the order in which the source lists its imports.
        return self._digest(sorted(identifiers))

    def _canonical(self, value: object) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))

    def _digest(self, value: object) -> str:
        return sha256(self._canonical(value).encode("utf-8")).hexdigest()


class ModuleCache:
    """Look up and persist per-module oleans in the shared build cache."""

    def __init__(self, store: OleanCache) -> None:
        self._store = store
        self._keys = ComputeModuleKeys()

    def keys(self, plan: BuildPlan, environment: Environment) -> ModuleKeys:
        return self._keys.compute(plan, environment)

    def find(self, environment: Environment, key: str, source: SourceFile) -> CachedModule | None:
        return self._store.find(
            environment.environment_id, key, source.module, source.path
        )

    def store(
        self,
        environment: Environment,
        key: str,
        source: SourceFile,
        olean: bytes,
        diagnostics: Sequence[Diagnostic],
    ) -> None:
        self._store.store(
            environment.environment_id,
            key,
            source.module,
            source.path,
            olean,
            diagnostics,
        )
