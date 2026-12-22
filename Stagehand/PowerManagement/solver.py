from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import os


MAX_EARTH_DISPERSION_MA = 30


class PowerSolverError(RuntimeError):
    pass


@dataclass(frozen=True)
class PowerInputNode:
    position: tuple
    consumption: int = 0
    label: str = ""
    object_uid: str = ""
    link_uid: str = ""
    object_name: str = ""
    link_index: int = -1
    link_type: int = -1
    model: int | str = ""
    mechanical_neighbors: frozenset = frozenset()
    earth_dispersion_ma: Decimal = Decimal(0)

    def __post_init__(self):
        # Preserve the decimal catalogue values when a sum is exactly 30 mA.
        try:
            dispersion = Decimal(str(self.earth_dispersion_ma))
        except InvalidOperation as exc:
            raise PowerSolverError(f"{self.label}: invalid earthDispersion-mA") from exc
        if not dispersion.is_finite() or dispersion < 0:
            raise PowerSolverError(f"{self.label}: invalid earthDispersion-mA")
        if dispersion > MAX_EARTH_DISPERSION_MA:
            raise PowerSolverError(
                f"{self.label}: earth leakage of {dispersion} mA exceeds the "
                f"{MAX_EARTH_DISPERSION_MA} mA limit for a single line."
            )
        object.__setattr__(self, "earth_dispersion_ma", dispersion)

    @property
    def has_load(self):
        return self.consumption > 0 or self.earth_dispersion_ma > 0


@dataclass(frozen=True)
class _PowerLine:
    anchor: int
    watts: int
    nodes: frozenset
    model: int | str
    earth_dispersion_ma: Decimal


def position_key(position):
    return tuple(round(float(value), 6) for value in position)


def _worker_count(item_count):
    if item_count <= 1:
        return 1
    cpu_count = os.cpu_count() or 1
    return max(1, min(cpu_count, item_count))


def _run_parallel(func, inputs):
    inputs = list(inputs)
    if len(inputs) <= 1:
        return [func(item) for item in inputs]

    with ThreadPoolExecutor(max_workers=_worker_count(len(inputs))) as executor:
        return list(executor.map(func, inputs))


class PowerSolver:
    def __init__(self, max_power_for_line=3000, delta_excess=10):
        self.nodes = []
        self.node_lookup = {}
        self.edges_index = []
        self.edges = []
        self.power_nodes = []
        self.power_node_consumptions = {}
        self.power_inputs = {}
        self.forward_distances = []
        self.start_node = 0
        self.max_power_for_line = int(max_power_for_line)
        self.delta_excess = int(delta_excess)

        self.steiner_parents = {}
        self.steiner_children = defaultdict(set)
        self.steiner_junctions = set()
        self.steiner_paths = defaultdict(set)
        self.steiner_nodes = set()

        self.power_lines_consumption = {}
        self.power_lines_dispersion_ma = {}
        self.power_lines_path = defaultdict(set)
        self.lines_patch = defaultdict(set)
        self.power_lines_per_node = {}

    def construct_indices(self, edge_positions, power_nodes, starting_node_position):
        graph = {}
        node_index = {}
        actual_index = 0

        for edge_start, edge_end in edge_positions:
            key_start = position_key(edge_start)
            key_end = position_key(edge_end)

            if key_start not in graph:
                graph[key_start] = []
                node_index[key_start] = actual_index
                actual_index += 1
            if key_end not in graph:
                graph[key_end] = []
                node_index[key_end] = actual_index
                actual_index += 1

            if key_start == key_end:
                continue

            graph[key_start].append(key_end)
            graph[key_end].append(key_start)

        if not graph:
            raise PowerSolverError("The power graph is empty.")

        self.nodes = [None] * actual_index
        self.edges_index = [0] * (actual_index + 1)
        self.edges = []

        for key, adjacent_keys in graph.items():
            node_id = node_index[key]
            self.nodes[node_id] = key
            self.edges_index[node_id] = len(self.edges)
            for adjacent_key in adjacent_keys:
                self.edges.append(node_index[adjacent_key])

        self.edges_index[actual_index] = len(self.edges)
        self.node_lookup = dict(node_index)

        self.power_nodes = []
        self.power_node_consumptions = {}
        self.power_inputs = {}
        for power_node in power_nodes:
            key = position_key(power_node.position)
            if key not in node_index:
                raise PowerSolverError(f"Power node is not present in graph: {power_node.label or key}")
            power_node_index = node_index[key]
            self.power_nodes.append(power_node_index)
            self.power_node_consumptions[power_node_index] = int(power_node.consumption)
            self.power_inputs[power_node_index] = power_node

        start_key = position_key(starting_node_position)
        if start_key not in node_index:
            raise PowerSolverError("Starting power node is not present in graph.")
        self.start_node = node_index[start_key]

    def solve(self, profiler=None):
        if not self.nodes:
            return

        if profiler is not None:
            profiler.step(
                "solver begin",
                nodes=len(self.nodes),
                edges=len(self.edges),
                power_nodes=len(self.power_nodes),
            )

        self.forward_distances = self._forward_distances()
        if profiler is not None:
            profiler.step("solver forward distances", distances=len(self.forward_distances))
        possible_routes_graph = [set() for _node in self.power_nodes]

        route_inputs = [
            (index, power_node)
            for index, power_node in enumerate(self.power_nodes)
            if self.forward_distances[power_node] != 0
        ]
        route_results = _run_parallel(self._backward_route, route_inputs)
        if profiler is not None:
            profiler.step("solver backward routes", route_inputs=len(route_inputs), route_results=len(route_results))

        used_node_counts = [0] * len(self.nodes)
        for route_index, used_nodes, possible_routes in route_results:
            possible_routes_graph[route_index] = possible_routes
            for node in used_nodes:
                used_node_counts[node] += 1
        if profiler is not None:
            profiler.step("solver count used nodes", used_nodes=sum(1 for count in used_node_counts if count > 0))

        graph = set()
        for possible_routes in possible_routes_graph:
            graph.update(possible_routes)
        if profiler is not None:
            profiler.step("solver merge possible route graph", route_edges=len(graph))

        used_node_counts[self.start_node] += 1
        steiner_edge_sets = _run_parallel(
            lambda power_node: self._layout_cables(power_node, graph, used_node_counts),
            self.power_nodes,
        )
        if profiler is not None:
            profiler.step("solver layout cables", power_nodes=len(self.power_nodes), edge_sets=len(steiner_edge_sets))

        parallel_steiner_edges = set()
        for edge_set in steiner_edge_sets:
            parallel_steiner_edges.update(edge_set)
        if profiler is not None:
            profiler.step("solver merge steiner edges", steiner_edges=len(parallel_steiner_edges))

        self._compute_steiner_tree(parallel_steiner_edges)
        if profiler is not None:
            profiler.step(
                "solver compute steiner tree",
                steiner_nodes=len(self.steiner_nodes),
                junctions=len(self.steiner_junctions),
            )
        self._calculate_steiner_paths()
        if profiler is not None:
            profiler.step("solver calculate steiner paths", paths=len(self.steiner_paths))
        steiner_snapshot = self._snapshot_steiner_state()
        self._optimize_steiner_tree(profiler=profiler)
        missing_power_nodes = self._missing_positive_power_nodes()
        if missing_power_nodes:
            if profiler is not None:
                profiler.step(
                    "solver optimize rollback",
                    missing_positive_power_nodes=len(missing_power_nodes),
                )
            self._restore_steiner_state(steiner_snapshot)
        if profiler is not None:
            profiler.step("solver optimize steiner tree", children=len(self.steiner_children))
        self._subdivide_power_lines()
        if profiler is not None:
            profiler.step("solver subdivide power lines", lines=len(self.power_lines_consumption))
        self._populate_power_lines_per_node()
        if profiler is not None:
            profiler.step("solver populate lines per node", nodes_with_lines=len(self.power_lines_per_node))

    def _forward_distances(self):
        distances = [0] * len(self.nodes)
        visited = set()
        to_update = {self.start_node}
        distance = 0

        while to_update:
            temp = list(to_update)
            to_update.clear()

            for actual_node in temp:
                distances[actual_node] = distance
                visited.add(actual_node)

            for actual_node in temp:
                start = self.edges_index[actual_node]
                end = self.edges_index[actual_node + 1]
                for edge_index in range(start, end):
                    child = self.edges[edge_index]
                    if child not in visited:
                        to_update.add(child)

            distance += 1

        return distances

    def _backward_route(self, route_input):
        route_index, power_node = route_input
        used_nodes = set()
        possible_routes = set()
        to_be_explored = {power_node}

        while to_be_explored:
            temp = list(to_be_explored)
            to_be_explored.clear()

            for actual_node in temp:
                used_nodes.add(actual_node)

            for actual_node in temp:
                start = self.edges_index[actual_node]
                end = self.edges_index[actual_node + 1]
                min_nodes = []
                min_distance = self.forward_distances[actual_node]

                for edge_index in range(start, end):
                    child = self.edges[edge_index]
                    child_distance = self.forward_distances[child]
                    if child_distance < min_distance:
                        min_distance = child_distance
                        min_nodes = [child]
                    elif child_distance == min_distance:
                        min_nodes.append(child)

                for node in min_nodes:
                    to_be_explored.add(node)
                    possible_routes.add((node, actual_node))

        return route_index, used_nodes, possible_routes

    def _layout_cables(self, initial_power_node, graph, number_of_lines_for_node):
        start_node = initial_power_node
        number_of_lines = 0
        steiner_edges = set()
        explored_nodes = [2**31 - 1] * len(self.edges_index)

        while True:
            to_be_explored = []
            start = self.edges_index[start_node]
            end = self.edges_index[start_node + 1]
            for edge_index in range(start, end):
                child = self.edges[edge_index]
                edge = (child, start_node)
                if edge in graph:
                    if number_of_lines_for_node[child] < number_of_lines:
                        continue
                    if number_of_lines_for_node[child] > number_of_lines:
                        to_be_explored = []
                        number_of_lines = number_of_lines_for_node[child]
                    to_be_explored.append(edge)

            if not to_be_explored:
                return steiner_edges

            if len(to_be_explored) == 1:
                steiner_edges.add(to_be_explored[0])
                start_node = to_be_explored[0][0]
                continue

            explored_nodes[start_node] = 0
            actual_step = 0
            to_be_sub_explored = {start_node}
            found = False

            while not found:
                if not to_be_sub_explored:
                    break

                actual_step += 1
                temp = list(to_be_sub_explored)
                to_be_sub_explored.clear()

                for actual_node in temp:
                    start = self.edges_index[actual_node]
                    end = self.edges_index[actual_node + 1]
                    for edge_index in range(start, end):
                        child = self.edges[edge_index]
                        edge = (child, actual_node)
                        if edge in graph:
                            if number_of_lines_for_node[child] < number_of_lines:
                                continue
                            if number_of_lines_for_node[child] > number_of_lines:
                                found = True
                            to_be_sub_explored.add(child)
                            explored_nodes[child] = actual_step

            if not found:
                return steiner_edges

            max_node = -1
            max_lines = 0
            for node in to_be_sub_explored:
                if number_of_lines_for_node[node] > max_lines:
                    max_lines = number_of_lines_for_node[node]
                    max_node = node

            step = explored_nodes[max_node]
            backtrack_actual_node = max_node
            while step > 0:
                start = self.edges_index[backtrack_actual_node]
                end = self.edges_index[backtrack_actual_node + 1]
                for edge_index in range(start, end):
                    child = self.edges[edge_index]
                    if explored_nodes[child] == step - 1:
                        steiner_edges.add((backtrack_actual_node, child))
                        backtrack_actual_node = child
                        step -= 1
                        break

            start_node = max_node

    def _compute_steiner_tree(self, steiner_edges):
        self.steiner_parents = {}
        self.steiner_children = defaultdict(set)
        self.steiner_junctions = set()
        self.steiner_nodes = set()
        steiner_nodes_count = set()

        for parent, child in steiner_edges:
            self.steiner_parents[child] = parent
            self.steiner_children[parent].add(child)
            self.steiner_nodes.add(child)

            if parent not in steiner_nodes_count:
                steiner_nodes_count.add(parent)
            else:
                self.steiner_junctions.add(parent)

        self.steiner_nodes.add(self.start_node)

    def _calculate_steiner_paths(self):
        self.steiner_paths = defaultdict(set)
        steiner_nodes = list(self.steiner_junctions)
        steiner_nodes.extend(self.power_nodes)

        for node in steiner_nodes:
            temp_node = node
            while temp_node in self.steiner_parents:
                temp_node = self.steiner_parents[temp_node]
                if len(self.steiner_children.get(temp_node, ())) > 1:
                    break

            if temp_node == node:
                continue

            self.steiner_paths[temp_node].add(node)

    def _snapshot_steiner_state(self):
        return {
            "parents": dict(self.steiner_parents),
            "children": defaultdict(set, {node: set(children) for node, children in self.steiner_children.items()}),
            "junctions": set(self.steiner_junctions),
            "paths": defaultdict(set, {node: set(children) for node, children in self.steiner_paths.items()}),
            "nodes": set(self.steiner_nodes),
        }

    def _restore_steiner_state(self, snapshot):
        self.steiner_parents = dict(snapshot["parents"])
        self.steiner_children = defaultdict(set, {node: set(children) for node, children in snapshot["children"].items()})
        self.steiner_junctions = set(snapshot["junctions"])
        self.steiner_paths = defaultdict(set, {node: set(children) for node, children in snapshot["paths"].items()})
        self.steiner_nodes = set(snapshot["nodes"])

    def _missing_positive_power_nodes(self):
        reachable = set()
        to_explore = deque([self.start_node])
        while to_explore:
            node = to_explore.popleft()
            if node in reachable:
                continue
            reachable.add(node)
            for child in self.steiner_paths.get(node, ()):
                to_explore.append(child)

        return tuple(
            node
            for node in self.power_nodes
            if node != self.start_node
            and self.power_inputs[node].has_load
            and node not in reachable
        )

    def _optimize_steiner_tree(self, profiler=None):
        to_check = {
            (parent, child)
            for parent, children in self.steiner_paths.items()
            for child in children
        }
        iteration = 0
        applied_improvements = 0
        if profiler is not None:
            profiler.step(
                "solver optimize steiner tree begin",
                initial_to_check=len(to_check),
                paths=len(self.steiner_paths),
            )

        while True:
            iteration += 1
            to_check_array = list(to_check)
            find_inputs = [
                (index, parent, child)
                for index, (parent, child) in enumerate(to_check_array)
            ]
            if profiler is not None:
                profiler.step(
                    "solver optimize iteration begin",
                    iteration=iteration,
                    to_check=len(to_check_array),
                    steiner_paths=len(self.steiner_paths),
                )

            best_results = _run_parallel(self._find_best_path, find_inputs)
            if profiler is not None:
                profiler.step(
                    "solver optimize find best paths",
                    iteration=iteration,
                    results=len(best_results),
                )

            to_check.clear()
            best_length_improvement = 0
            best_index = -1
            best_paths = [[] for _item in to_check_array]
            length_improvements = [0] * len(to_check_array)

            guard_reasons = defaultdict(int)
            for result in best_results:
                if len(result) == 3:
                    index, best_path, length_improvement = result
                    guard_reason = ""
                else:
                    index, best_path, length_improvement, guard_reason = result
                best_paths[index] = best_path
                length_improvements[index] = length_improvement
                if guard_reason:
                    guard_reasons[guard_reason] += 1
                if best_path:
                    to_check.add(to_check_array[index])
                    if length_improvement > best_length_improvement:
                        best_length_improvement = length_improvement
                        best_index = index

            if profiler is not None:
                profiler.step(
                    "solver optimize scan results",
                    iteration=iteration,
                    candidates_with_improvement=len(to_check),
                    best_improvement=best_length_improvement,
                )
                if guard_reasons:
                    profiler.step(
                        "solver optimize guarded candidates",
                        iteration=iteration,
                        guarded=sum(guard_reasons.values()),
                        reasons=dict(guard_reasons),
                    )

            if best_index == -1:
                if profiler is not None:
                    profiler.step(
                        "solver optimize steiner tree end",
                        iterations=iteration,
                        applied_improvements=applied_improvements,
                    )
                break

            target_parent, target_child = to_check_array[best_index]
            best_path = best_paths[best_index]
            if profiler is not None:
                profiler.step(
                    "solver optimize apply begin",
                    iteration=iteration,
                    target_parent=target_parent,
                    target_child=target_child,
                    best_path_length=len(best_path),
                    best_improvement=best_length_improvement,
                )

            node = target_child
            removed_links = 0
            visited_chain = set()
            parent_chain = []
            invalid_chain = False
            while True:
                parent = self.steiner_parents.get(node)
                if parent is None or node in visited_chain or parent in visited_chain:
                    invalid_chain = True
                    break
                parent_chain.append((parent, node))
                if parent == target_parent:
                    break
                visited_chain.add(node)
                node = parent

            if invalid_chain:
                if profiler is not None:
                    profiler.step(
                        "solver optimize abort invalid parent chain",
                        iteration=iteration,
                        target_parent=target_parent,
                        target_child=target_child,
                        checked_links=len(parent_chain),
                    )
                break

            for parent, node in parent_chain:
                if parent != target_parent:
                    self.steiner_nodes.discard(parent)
                self._remove_steiner_link(parent, node, to_check)
                removed_links += 1
            if profiler is not None:
                profiler.step(
                    "solver optimize removed old path",
                    iteration=iteration,
                    removed_links=removed_links,
                    to_check=len(to_check),
                )

            added_links = 0
            for index in range(len(best_path) - 1):
                parent = best_path[index]
                child = best_path[index + 1]
                self._add_steiner_link(parent, child, to_check)
                added_links += 1
            if profiler is not None:
                profiler.step(
                    "solver optimize added new path",
                    iteration=iteration,
                    added_links=added_links,
                    to_check=len(to_check),
                )

            self.steiner_paths[target_parent].discard(target_child)
            if not self.steiner_paths[target_parent]:
                del self.steiner_paths[target_parent]
            self.steiner_paths[best_path[0]].add(target_child)
            applied_improvements += 1
            if profiler is not None:
                profiler.step(
                    "solver optimize apply best path",
                    iteration=iteration,
                    best_path_length=len(best_path),
                    removed_links=removed_links,
                    added_links=added_links,
                    next_to_check=len(to_check),
                )

    def _remove_steiner_link(self, parent, child, to_check):
        if child in self.steiner_parents and self.steiner_parents[child] == parent:
            del self.steiner_parents[child]

        if parent in self.steiner_children:
            self.steiner_children[parent].discard(child)
            if not self.steiner_children[parent]:
                del self.steiner_children[parent]

        if parent in self.steiner_junctions and len(self.steiner_children.get(parent, ())) <= 1:
            self.steiner_junctions.discard(parent)

            pp = parent
            visited_pp = set()
            while pp not in self.steiner_junctions:
                if pp in visited_pp or pp not in self.steiner_parents:
                    break
                visited_pp.add(pp)
                pp = self.steiner_parents[pp]

            cc = parent
            visited_cc = set()
            while cc not in self.steiner_junctions:
                children = self.steiner_children.get(cc)
                if cc in visited_cc or not children:
                    break
                visited_cc.add(cc)
                cc = next(iter(children))

            self.steiner_paths[pp].discard(parent)
            if not self.steiner_paths[pp]:
                self.steiner_paths.pop(pp, None)
            self.steiner_paths[parent].discard(cc)
            if not self.steiner_paths[parent]:
                self.steiner_paths.pop(parent, None)
            self.steiner_paths[pp].add(cc)

            to_check.add((pp, cc))
            to_check.discard((pp, parent))
            to_check.discard((parent, cc))

    def _add_steiner_link(self, parent, child, to_check):
        self.steiner_parents[child] = parent
        self.steiner_children[parent].add(child)
        self.steiner_nodes.add(parent)
        self.steiner_nodes.add(child)

        if parent not in self.steiner_junctions and len(self.steiner_children[parent]) > 1:
            pp = parent
            visited_pp = set()
            while pp not in self.steiner_junctions:
                if pp in visited_pp or pp not in self.steiner_parents:
                    break
                visited_pp.add(pp)
                pp = self.steiner_parents[pp]

            cc = parent
            visited_cc = set()
            while cc not in self.steiner_junctions:
                children = self.steiner_children.get(cc)
                if cc in visited_cc or not children:
                    break
                visited_cc.add(cc)
                next_child = None
                for candidate in children:
                    if candidate != child:
                        next_child = candidate
                        break
                if next_child is None:
                    break
                cc = next_child

            self.steiner_paths[pp].add(parent)
            self.steiner_paths[parent].add(cc)
            self.steiner_paths[pp].discard(cc)
            if not self.steiner_paths[pp]:
                self.steiner_paths.pop(pp, None)
            self.steiner_junctions.add(parent)

            to_check.add((pp, parent))
            to_check.add((parent, cc))
            to_check.discard((pp, cc))

    def _find_best_path(self, find_input):
        write_index, parent_node, starting_node = find_input
        actual_node = starting_node
        actual_distance = 0
        visited_actual = set()
        while actual_node in self.steiner_parents:
            if actual_node in visited_actual:
                return write_index, [], 0, "cycle_parent_chain"
            visited_actual.add(actual_node)
            actual_distance += 1
            if self.steiner_parents[actual_node] == parent_node:
                break
            actual_node = self.steiner_parents[actual_node]

        valid = set()
        visited_valid = {parent_node}
        to_be_explored = deque([parent_node])
        while to_be_explored:
            node = to_be_explored.popleft()
            for child in self.steiner_children.get(node, ()):
                if child == actual_node or child in visited_valid:
                    continue
                visited_valid.add(child)
                valid.add(child)
                to_be_explored.append(child)

        parent = {}
        distance = {starting_node: 0}
        explored = set()
        guard_reason = ""
        to_be_explored.append(starting_node)

        while to_be_explored:
            actual_node = to_be_explored.popleft()
            start = self.edges_index[actual_node]
            end = self.edges_index[actual_node + 1]
            child_to_check = set(self.edges[start:end])

            for child in child_to_check:
                if child in parent:
                    continue
                if child in explored:
                    continue

                parent[child] = actual_node
                distance[child] = distance[actual_node] + 1
                if distance[child] >= actual_distance:
                    continue

                if child not in valid:
                    to_be_explored.append(child)
                    continue

                remaining_distance = actual_distance - distance[child] + self.delta_excess
                temp = child
                visited_temp = set()
                while temp != parent_node:
                    if temp in visited_temp or temp not in self.steiner_parents:
                        guard_reason = "invalid_remaining_chain"
                        remaining_distance = -1
                        break
                    visited_temp.add(temp)
                    temp = self.steiner_parents[temp]
                    remaining_distance -= 1
                    if remaining_distance < 0:
                        break
                if remaining_distance < 0:
                    continue

                best_path = []
                temp = child
                while temp in parent:
                    best_path.append(temp)
                    temp = parent[temp]
                best_path.append(starting_node)
                return write_index, best_path, actual_distance - distance[child], ""

            explored.add(actual_node)

        return write_index, [], 0, guard_reason

    def _subdivide_power_lines(self):
        self.power_lines_consumption = {}
        self.power_lines_dispersion_ma = {}
        self.power_lines_path = defaultdict(set)
        self.lines_patch = defaultdict(set)

        order = []
        to_be_explored = deque([self.start_node])
        order.append((self.start_node, -1))

        while to_be_explored:
            actual_node = to_be_explored.popleft()
            if actual_node in self.steiner_paths:
                for child in self.steiner_paths[actual_node]:
                    order.append((child, actual_node))
                    to_be_explored.append(child)

        order.reverse()
        lines = {}
        attached = {}
        for node, _ in order:
            if node in self.steiner_paths:
                continue
            inlet = self.power_inputs.get(node)
            line_id = len(lines) + len(attached)
            line = _PowerLine(
                node, self.power_node_consumptions.get(node, 0), frozenset({node}),
                inlet.model if inlet else "",
                inlet.earth_dispersion_ma if inlet else Decimal(0),
            )
            if inlet and inlet.mechanical_neighbors:
                attached[line_id] = line
            else:
                lines[line_id] = line

        # Complete each priority across the whole tree before allowing the next.
        # Otherwise a mixed line can take a load before its peers reach the junction.
        if attached:
            lines.update(self._merge_lines(order, attached, self._mechanically_connected))
        models = {line.model for line in lines.values()}
        grouped = self._merge_lines(order, lines, self._same_model) if len(models) > 1 else lines
        preferred = self._merge_lines(order, grouped)

        # Keep mechanical groups intact. Relax model preference only for a
        # strict reduction in the number of occupied outlets.
        if len(grouped) < len(lines):
            mixed = self._merge_lines(order, lines)
            if self._outlet_count(mixed) < self._outlet_count(preferred):
                preferred = mixed

        for line_id, line in preferred.items():
            self.power_lines_consumption[line_id] = line.watts
            self.power_lines_dispersion_ma[line_id] = line.earth_dispersion_ma
            self.power_lines_path[line_id].update(line.nodes)
            for node in line.nodes:
                self.lines_patch[node].add(line_id)
        for node, parent in order:
            if parent != -1:
                self.lines_patch[parent].update(self.lines_patch[node])

    @staticmethod
    def _outlet_count(lines):
        return sum(line.watts > 0 or line.earth_dispersion_ma > 0 for line in lines.values())

    def _mechanically_connected(self, first, second):
        return any(
            self.power_inputs[b].object_uid in self.power_inputs[a].mechanical_neighbors
            for a in first.nodes
            for b in second.nodes
        )

    @staticmethod
    def _same_model(first, second):
        return bool(first.model) and first.model == second.model

    def _merge_lines(self, order, lines, can_merge=None):
        # A previously merged circuit enters the next pass at its common junction.
        result = lines.copy()
        pending = defaultdict(list)
        for line_id, line in lines.items():
            if line.watts < self.max_power_for_line:
                pending[line.anchor].append(line_id)
        for node, parent in order:
            candidates = pending.pop(node, [])
            candidates.sort(key=lambda key: (-result[key].watts, key))
            for index, first_id in enumerate(candidates):
                other = index + 1
                first = result[first_id]
                while other < len(candidates) and first.watts < self.max_power_for_line:
                    second_id = candidates[other]
                    second = result[second_id]
                    watts = first.watts + second.watts
                    dispersion = first.earth_dispersion_ma + second.earth_dispersion_ma
                    if watts > self.max_power_for_line or dispersion > MAX_EARTH_DISPERSION_MA:
                        other += 1
                        continue
                    if can_merge and not can_merge(first, second):
                        other += 1
                        continue
                    first = _PowerLine(
                        node, watts, first.nodes | second.nodes,
                        first.model if first.model == second.model else "",
                        dispersion,
                    )
                    result[first_id] = first
                    del result[second_id]
                    candidates.pop(other)
                    # The new members may connect to an earlier skipped neighbour.
                    other = index + 1
                if parent != -1 and first.watts < self.max_power_for_line:
                    pending[parent].append(first_id)
        return result

    def _populate_power_lines_per_node(self):
        self.power_lines_per_node = {
            node: set()
            for node in self.steiner_parents.keys()
        }
        self.power_lines_per_node[self.start_node] = set(self.power_lines_consumption.keys())

        for line in list(self.power_lines_consumption.keys()):
            to_explore = set(self.power_lines_path.get(line, ()))
            for node in to_explore:
                actual = node
                while actual in self.steiner_parents:
                    self.power_lines_per_node.setdefault(actual, set())
                    if line in self.power_lines_per_node[actual]:
                        break
                    self.power_lines_per_node[actual].add(line)
                    actual = self.steiner_parents[actual]
