import heapq
from collections.abc import Mapping

from minerva.application.environment.model import Environment
from minerva.application.error import DomainError
from minerva.application.graph.model import BuildPlan, ModuleNode
from minerva.application.snapshot.model import Snapshot

MODULE_SEPARATOR = "."


class PlanBuild:
    """Resolve a snapshot's import graph and order the modules to compile.

    Only the dependency closures of the roots are built. Explicitly empty roots
    produce an empty plan; an empty snapshot is the only way inferred roots come
    out empty.
    """

    def plan(self, snapshot: Snapshot, environment: Environment) -> BuildPlan:
        nodes = self._module_graph(snapshot, environment.modules)
        self._reject_cycles(nodes)
        closure = self._closure(nodes, snapshot.roots)
        ordered = self._topological_order(nodes, closure)
        if len(ordered) != len(closure):
            raise DomainError("import_cycle", "import cycle in the snapshot")
        return BuildPlan(files=tuple(nodes[module].source for module in ordered))

    def _module_graph(self, snapshot: Snapshot, environment_modules: frozenset[str]) -> dict[str, ModuleNode]:
        sources = {source.module: source for source in snapshot.files}
        nodes: dict[str, ModuleNode] = {}
        for module in sorted(sources):
            dependencies: list[str] = []
            for imported in sources[module].imports:
                if imported in sources:
                    dependencies.append(imported)
                elif not self._provided_by_environment(imported, environment_modules):
                    raise DomainError(
                        "import_not_found",
                        f"module {module!r} imports {imported!r}, which is neither in "
                        "this snapshot nor provided by the environment",
                    )
            nodes[module] = ModuleNode(
                source=sources[module],
                dependencies=tuple(dict.fromkeys(dependencies)),
            )
        return nodes

    def _provided_by_environment(self, module: str, environment_modules: frozenset[str]) -> bool:
        root = module.partition(MODULE_SEPARATOR)[0]
        return root in environment_modules

    def _reject_cycles(self, nodes: Mapping[str, ModuleNode]) -> None:
        ordered = self._topological_order(nodes, frozenset(nodes))
        if len(ordered) != len(nodes):
            unresolved = sorted(set(nodes) - set(ordered))
            raise DomainError(
                "import_cycle",
                "import cycle among: " + ", ".join(unresolved),
            )

    def _closure(self, nodes: Mapping[str, ModuleNode], roots: tuple[str, ...]) -> frozenset[str]:
        closure: set[str] = set()
        pending = list(roots)
        while pending:
            module = pending.pop()
            if module in closure:
                continue
            closure.add(module)
            pending.extend(nodes[module].dependencies)
        return frozenset(closure)

    def _topological_order(
        self,
        nodes: Mapping[str, ModuleNode],
        modules: frozenset[str],
    ) -> tuple[str, ...]:
        remaining = {
            module: set(nodes[module].dependencies) & modules for module in modules
        }
        dependents: dict[str, list[str]] = {module: [] for module in modules}
        for module, dependencies in remaining.items():
            for dependency in dependencies:
                dependents[dependency].append(module)

        ready = [module for module, dependencies in remaining.items() if not dependencies]
        heapq.heapify(ready)
        ordered: list[str] = []
        while ready:
            module = heapq.heappop(ready)
            ordered.append(module)
            for dependent in dependents[module]:
                dependencies = remaining[dependent]
                dependencies.discard(module)
                if not dependencies:
                    heapq.heappush(ready, dependent)
        return tuple(ordered)
