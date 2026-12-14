from collections import defaultdict
from typing import NamedTuple


class OutletCandidate(NamedTuple):
    line_id: int
    outlet_index: int
    destinations: tuple
    hops: int
    distance_squared: float


def _imbalance(loads):
    peak = max(loads)
    return peak, peak - min(loads)


def _phase_totals(patch, outlet_phases, watts):
    loads = [0, 0, 0]
    for line_id, candidate in patch.items():
        loads[outlet_phases[candidate.outlet_index] - 1] += watts[line_id]
    return loads


def _match_phases(line_ids, phases, choices, outlets):
    matches = {}
    used = set()
    candidates = sorted(
        (
            candidate
            for line_id, phase in zip(line_ids, phases)
            for candidate in choices[line_id][phase]
            if candidate.outlet_index in outlets
        ),
        key=lambda candidate: (candidate.hops, candidate.distance_squared, candidate.outlet_index, candidate.line_id),
    )
    for candidate in candidates:
        if candidate.line_id not in matches and candidate.outlet_index not in used:
            matches[candidate.line_id] = candidate
            used.add(candidate.outlet_index)
    return matches


def balance_panel(initial, candidates, outlet_phases, watts, other_feeder_loads=(0, 0, 0)):
    """Repatch lines on the same panel, using only outlets that reach the same loads."""
    if not initial:
        return initial

    choices = {}
    counts = {}
    outlets_by_group = {}
    used_by_group = set()
    group_by_line = {}
    for line_id, current in initial.items():
        by_phase = [[], [], []]
        for candidate in candidates[line_id]:
            phase = outlet_phases[candidate.outlet_index]
            if phase and candidate.destinations == current.destinations:
                by_phase[phase - 1].append(candidate)
        group = frozenset(candidate.outlet_index for phase in by_phase for candidate in phase)
        if group not in counts:
            # With an undirected route graph, distinct groups belong to disconnected components.
            if not group or group & used_by_group:
                return initial
            used_by_group.update(group)
            counts[group] = [len(phase) for phase in by_phase]
            outlets_by_group[group] = [
                sorted(candidate.outlet_index for candidate in phase) for phase in by_phase
            ]
        group_by_line[line_id] = group
        choices[line_id] = by_phase

    line_ids = sorted(initial, key=lambda line_id: (-watts[line_id], line_id))
    initial_phases = [outlet_phases[initial[line_id].outlet_index] - 1 for line_id in line_ids]
    weights = [watts[line_id] for line_id in line_ids]
    initial_loads = _phase_totals(initial, outlet_phases, watts)
    if _imbalance(initial_loads)[1] == 0 and len(initial) == len(used_by_group):
        return initial

    def balance_score(loads):
        feeder_loads = [local + other for local, other in zip(loads, other_feeder_loads)]
        return (*_imbalance(loads), *_imbalance(feeder_loads))

    def first_outlets(remaining):
        return tuple(sorted(
            outlet
            for group, phases in outlets_by_group.items()
            for outlets, free in zip(phases, remaining[group])
            for outlet in outlets[:len(outlets) - free]
        ))

    # Compare port numbers before using route length to break ties.
    distances = [
        [min((candidate.hops, candidate.distance_squared) for candidate in phase) if phase else (0, 0)
         for phase in choices[line_id]]
        for line_id in line_ids
    ]
    best_phases = initial_phases
    initial_remaining = {group: remaining.copy() for group, remaining in counts.items()}
    for line_id, phase in zip(line_ids, initial_phases):
        initial_remaining[group_by_line[line_id]][phase] -= 1
    best_score = None
    loads = [0, 0, 0]
    selected = []

    def available_phases(index, free_by_group):
        group = group_by_line[line_ids[index]]
        remaining = free_by_group[group]
        return sorted(
            (phase for phase, slots in enumerate(remaining) if slots),
            key=lambda phase: (
                loads[phase], outlets_by_group[group][phase][-remaining[phase]], distances[index][phase]
            ),
        )

    # A largest-first assignment provides a useful starting bound and also
    # keeps the work predictable for custom panels with many more outlets.
    greedy_counts = {group: remaining.copy() for group, remaining in counts.items()}
    greedy = []
    for index, (line_id, weight) in enumerate(zip(line_ids, weights)):
        remaining = greedy_counts[group_by_line[line_id]]
        phase = available_phases(index, greedy_counts)[0]
        remaining[phase] -= 1
        loads[phase] += weight
        greedy.append(phase)

    def consider(phases, score_loads, remaining, hops, distance):
        nonlocal best_phases, best_score
        score = (balance_score(score_loads), first_outlets(remaining), hops, distance)
        if best_score is None or score < best_score:
            best_phases = list(phases)
            best_score = score

    for phases, phase_loads, remaining in (
        (initial_phases, initial_loads, initial_remaining),
        (greedy, loads, greedy_counts),
    ):
        routes = [distances[index][phase] for index, phase in enumerate(phases)]
        consider(phases, phase_loads, remaining, sum(route[0] for route in routes), sum(route[1] for route in routes))
    loads[:] = (0, 0, 0)

    def search(index, hops, distance):
        if max(loads) > best_score[0][0]:
            return
        if index == len(line_ids):
            consider(selected, loads, counts, hops, distance)
            return
        remaining = counts[group_by_line[line_ids[index]]]
        weight = weights[index]
        for phase in available_phases(index, counts):
            remaining[phase] -= 1
            loads[phase] += weight
            selected.append(phase)
            next_hops, next_distance = distances[index][phase]
            search(index + 1, hops + next_hops, distance + next_distance)
            selected.pop()
            loads[phase] -= weight
            remaining[phase] += 1

    if len(line_ids) <= 12:
        search(0, 0, 0)

    matches = _match_phases(line_ids, best_phases, choices, set(best_score[1]))
    if matches.keys() != initial.keys():
        return initial
    initial_outlets = tuple(sorted(candidate.outlet_index for candidate in initial.values()))
    if best_score[:2] == (balance_score(initial_loads), initial_outlets) and (
        sum(candidate.hops for candidate in matches.values()),
        sum(candidate.distance_squared for candidate in matches.values()),
    ) >= (
        sum(candidate.hops for candidate in initial.values()),
        sum(candidate.distance_squared for candidate in initial.values()),
    ):
        return initial
    return matches


def balance_panels(initial_by_panel, candidates_by_panel, phases, watts, feeders):
    """Prefer complementary phase patches on panels sharing a supply."""
    panel_loads = {
        panel: _phase_totals(initial, phases, watts) for panel, initial in initial_by_panel.items()
    }
    feeder_loads = defaultdict(lambda: [0, 0, 0])
    for panel, loads in panel_loads.items():
        if panel in feeders:
            total = feeder_loads[feeders[panel]]
            for phase, load in enumerate(loads):
                total[phase] += load

    patch = {}
    for panel in sorted(initial_by_panel, key=lambda uid: (-sum(panel_loads[uid]), uid)):
        feeder = feeder_loads.get(feeders.get(panel))
        other_loads = (
            [total - local for total, local in zip(feeder, panel_loads[panel])]
            if feeder is not None else (0, 0, 0)
        )
        balanced = balance_panel(initial_by_panel[panel], candidates_by_panel[panel], phases, watts, other_loads)
        patch.update(balanced)
        if feeder is not None:
            feeder[:] = [other + local for other, local in zip(other_loads, _phase_totals(balanced, phases, watts))]
    return patch
