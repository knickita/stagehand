from collections import defaultdict


def _compressed_edges(children, root):
    """Keep the outlet, split points and load sockets in a directed route tree."""
    edges = []
    pending = [(None, child) for child in reversed(children[root])]
    while pending:
        parent, vertex = pending.pop()
        targets = children.get(vertex, ())
        if len(targets) == 1:
            pending.append((parent, targets[0]))
        elif targets:
            edges.append((parent, vertex))
            pending.extend((vertex, child) for child in reversed(targets))
        elif isinstance(vertex, str):
            edges.append((parent, vertex))
    return edges


def power_line_topology(assignments, routes, input_uids_by_node):
    """Return one schematic tree per outlet using the routes sent to the 3D mesh."""
    topology = {}
    for line_id, assignment in assignments.items():
        loads = {
            node: input_uids_by_node[node]
            for node in assignment.destination_node_ids
            if node in input_uids_by_node
        }
        if len(loads) < 2:
            continue

        children = defaultdict(list)
        # A load attached to the trunk is a leaf of the schematic, even when
        # its position in the route also has an outgoing cable segment.
        for node, uid in loads.items():
            children[node].append(uid)
        for parent, child in sorted(routes.get(line_id, ())):
            children[parent].append(child)

        root = assignment.output_node_id
        edges = _compressed_edges(children, root)
        if len(children[root]) > 1:
            # A split right at the outlet still has one lead from the outlet.
            edges = [(None, root)] + [
                (root if parent is None else parent, target) for parent, target in edges
            ]
        topology[assignment.output_link_uid] = edges
    return topology


def visible_route_edges(edges, load_uids):
    """Trim routes to their visible generated loads and remove redundant splits."""
    parents = {target: parent for parent, target in edges}
    keep = set(load_uids).intersection(parents)
    pending = list(keep)
    while pending:
        parent = parents[pending.pop()]
        if parent in parents and parent not in keep:
            keep.add(parent)
            pending.append(parent)

    children = defaultdict(list)
    for parent, target in edges:
        if target in keep:
            children[parent].append(target)
    return _compressed_edges(children, None)


def outlet_load(outlet, destinations, outputs_by_node, watts, phases, three_phase):
    """Return downstream watts as (unassigned/mono, L1, L2, L3)."""
    origin = outlet.node
    phase = None if outlet in three_phase else 0
    pending = [(node, phase) for node in destinations.get(outlet, ())]
    visited = set()
    loads = defaultdict(set)
    while pending:
        node, phase = pending.pop()
        if node == origin or (node, phase) in visited:
            continue
        visited.add((node, phase))
        if watts[node] > 0:
            loads[node].add(phase or 0)
        for output in outputs_by_node[node]:
            next_phase = phases[output] if phase is None and output not in three_phase else phase
            pending.extend((target, next_phase) for target in destinations.get(output, ()))

    totals = [0.0, 0.0, 0.0, 0.0]
    for node, load_phases in loads.items():
        phase = next(iter(load_phases)) if len(load_phases) == 1 else 0
        totals[phase] += watts[node]
    return totals
