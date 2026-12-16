"""
QMLTopology - the asking order and the dependency graph behind it.

The interview's order is the one ``asking_order`` computes from the
questionnaire text alone (a census of what each condition and codeBlock reads
and may bind, the D91 accumulator rule, a stable cycle-tolerant Kahn order
that breaks a cycle only at one of its own edges). This class is the one
surface every reader of the order uses: ``FlowProcessor`` freezes
``topological_order`` into a survey's navigation path, ``StaticBuilder``
lowers its conditions and codeBlocks in it, and the diagram IR, guard tree,
path-based validation and scorecard read it. It needs no solver model, so the
builder reads it before it lowers anything, and the model and the walk agree
on the order by construction.
"""

import logging
from collections import deque

from askalot_qml.core.asking_order import AskingOrder, asking_order
from askalot_qml.models.qml_state import QMLState


class QMLTopology:
    """
    Topology analysis for questionnaire items, from the text alone.

    ``dependencies`` maps each item to the items it waits for (variables
    resolved through every binder, accumulators read in file order),
    ``topological_order`` is the asking order (always total: cycle members
    keep file order at their natural place), and ``cycles`` holds one closed
    path per cycle the order broke.
    """

    def __init__(self, questionnaire_state: QMLState):
        self.logger = logging.getLogger(__name__)
        self.state = questionnaire_state
        self.asking: AskingOrder = asking_order(questionnaire_state)
        self.items = list(self.asking.census.items)
        self.dependencies: dict[str, set[str]] = {item: set(self.asking.dependencies.get(item, ())) for item in self.items}
        self.reverse_dependencies: dict[str, set[str]] = {item: set() for item in self.items}
        for item_id, deps in self.dependencies.items():
            for dep in deps:
                if dep in self.reverse_dependencies:
                    self.reverse_dependencies[dep].add(item_id)
        self.topological_order: list[str] = list(self.asking.order)
        self.cycles: list[list[str]] = [list(cycle) for cycle in self.asking.cycles]
        self.has_cycles: bool = self.asking.has_cycles
        for number, cycle in enumerate(self.cycles, 1):
            self.logger.warning(f"  Cycle {number}: {' -> '.join(cycle)}")

    @property
    def accumulators(self) -> frozenset[str]:
        """The variables read in file order (D91)."""
        return self.asking.accumulators

    def get_topological_order(self) -> list[str]:
        """The asking order: always total, cycle members in file order at
        their natural place (``has_cycles`` says whether a cycle was broken)."""
        return self.topological_order.copy()

    def get_cycles(self) -> list[list[str]]:
        """Get all detected cycles."""
        return self.cycles.copy()

    def get_dependency_chains(self) -> dict[str, set[str]]:
        """
        Get dependency chains for each item.
        Returns a dict mapping each item to its dependencies.
        """
        return {item_id: deps.copy() for item_id, deps in self.dependencies.items()}

    def get_components(self) -> list[set[str]]:
        """
        Get connected components in the dependency graph.
        Each component is a set of interdependent items.
        """
        visited = set()
        components = []

        def explore_component(start_item: str) -> set[str]:
            """Explore a component using BFS."""
            component = set()
            queue = deque([start_item])

            while queue:
                current = queue.popleft()
                if current in visited:
                    continue

                visited.add(current)
                component.add(current)

                # Add items this depends on
                for dep in self.dependencies.get(current, set()):
                    if dep not in visited:
                        queue.append(dep)

                # Add items that depend on this
                for dep in self.reverse_dependencies.get(current, set()):
                    if dep not in visited:
                        queue.append(dep)

            return component

        # Process items
        for item_id in self.items:
            if item_id not in visited:
                component = explore_component(item_id)
                components.append(component)

        self.logger.debug(f"Found {len(components)} connected components")
        return components

    def get_statistics(self) -> dict[str, any]:
        """Get statistics about the dependency topology."""
        components = self.get_components()
        stats = {
            "total_items": len(self.items),
            "total_components": len(components),
            "has_cycles": self.has_cycles,
            "num_cycles": len(self.cycles),
            "cycles": self.get_cycles() if self.has_cycles else [],
            "topological_order_exists": True,
            "topological_order": self.topological_order,
        }

        # Component sizes
        stats["component_sizes"] = [len(c) for c in components]
        stats["isolated_items"] = len([c for c in components if len(c) == 1])

        # Dependency stats
        total_dependencies = sum(len(deps) for deps in self.dependencies.values())
        stats["total_dependencies"] = total_dependencies
        stats["items_with_dependencies"] = len(
            [item for item, deps in self.dependencies.items() if deps]
        )

        # Find most dependent items
        if self.dependencies:
            most_dependent = max(self.dependencies.items(), key=lambda x: len(x[1]))
            if most_dependent[1]:  # Has dependencies
                stats["most_dependent_item"] = (most_dependent[0], len(most_dependent[1]))

        # Find most depended upon items
        if self.reverse_dependencies:
            most_depended_upon = max(self.reverse_dependencies.items(), key=lambda x: len(x[1]))
            if most_depended_upon[1]:  # Has dependents
                stats["most_depended_upon_item"] = (
                    most_depended_upon[0],
                    len(most_depended_upon[1]),
                )

        return stats

    def get_dependency_layers(self) -> list[set[str]]:
        """
        Group items into layers based on their dependencies.
        Items in the same layer have no dependencies on each other.
        """
        if self.has_cycles:
            # If there are cycles, we can't create proper layers
            # Return all items in a single layer
            return [set(self.items)]

        layers = []
        remaining = set(self.items)
        processed = set()

        while remaining:
            # Find items that have no unprocessed dependencies
            current_layer = set()

            for item_id in remaining:
                dependencies = self.dependencies.get(item_id, set())
                # Check if all dependencies have been processed
                if dependencies.issubset(processed):
                    current_layer.add(item_id)

            if not current_layer:
                # No progress possible - should not happen if cycle detection works
                self.logger.warning("Cannot create dependency layers - possible undetected cycles")
                # Add remaining items as a final layer
                layers.append(remaining)
                break

            layers.append(current_layer)
            processed.update(current_layer)
            remaining -= current_layer

        return layers

    def can_reach(self, from_item: str, to_item: str) -> bool:
        """Whether ``from_item`` depends, directly or not, on ``to_item``."""
        if from_item == to_item:
            return True

        # Use BFS to check reachability
        visited = set()
        queue = deque([from_item])

        while queue:
            current = queue.popleft()
            if current == to_item:
                return True

            if current in visited:
                continue

            visited.add(current)

            # Add items that current depends on
            for dep in self.dependencies.get(current, set()):
                if dep not in visited:
                    queue.append(dep)

        return False

    def debug_dump(self) -> str:
        """Generate debug output."""
        lines = []
        lines.append("=" * 60)
        lines.append("QML TOPOLOGY DEBUG DUMP")
        lines.append("=" * 60)

        lines.append("\n📊 Summary:")
        lines.append(f"  Total items: {len(self.items)}")
        lines.append(f"  Has cycles: {self.has_cycles}")
        lines.append(f"  Number of cycles: {len(self.cycles)}")

        if self.cycles:
            lines.append("\n⚠️  Cycles Detected:")
            for i, cycle in enumerate(self.cycles):
                lines.append(f"  Cycle {i + 1}: {' -> '.join(cycle)}")

        lines.append("\n🔗 Dependencies (from the text census):")
        for item_id in self.items:
            deps = self.dependencies.get(item_id, set())
            if deps:
                lines.append(f"  {item_id} depends on: {', '.join(sorted(deps))}")

        lines.append("\n🔄 Reverse Dependencies:")
        for item_id in self.items:
            rev_deps = self.reverse_dependencies.get(item_id, set())
            if rev_deps:
                lines.append(f"  {item_id} is depended on by: {', '.join(sorted(rev_deps))}")

        if self.topological_order:
            lines.append("\n📋 Topological Order (Kahn's Algorithm):")
            lines.append(f"  {' -> '.join(self.topological_order)}")

        # Components
        components = self.get_components()
        lines.append(f"\n🏝️  Connected Components ({len(components)}):")
        for i, component in enumerate(components):
            lines.append(f"  Component {i + 1}: {', '.join(sorted(component))}")

        return "\n".join(lines)
