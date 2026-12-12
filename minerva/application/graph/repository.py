from typing import Protocol

from minerva.application.environment.model import Environment
from minerva.application.graph.model import BuildPlan
from minerva.application.snapshot.model import Snapshot


class BuildPlanner(Protocol):
    """Validate a snapshot's import graph and order the modules to compile."""

    def plan(self, snapshot: Snapshot, environment: Environment) -> BuildPlan: ...
