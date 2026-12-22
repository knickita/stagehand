"""Deterministic 2D dimension placement with explicit geometric conflicts."""

import math


def rectangle_boundary(rectangles, precision=4):
    """Oriented, merged union edges; occupied area stays on the left.

    Coordinate compression also splits partially shared edges and T junctions.
    Interior holes retain their own clockwise boundary.
    """
    rectangles = sorted(set(tuple(round(v, precision) for v in rect) for rect in rectangles))
    rectangles = [r for r in rectangles if r[2] > r[0] and r[3] > r[1]]
    if not rectangles:
        return []
    xs = sorted({v for r in rectangles for v in (r[0], r[2])})
    ys = sorted({v for r in rectangles for v in (r[1], r[3])})
    xi, yi = {v: i for i, v in enumerate(xs)}, {v: i for i, v in enumerate(ys)}
    cells = set()
    for x0, y0, x1, y1 in rectangles:
        cells.update((i, j) for i in range(xi[x0], xi[x1]) for j in range(yi[y0], yi[y1]))
    lines = {}
    for i, j in sorted(cells):
        for neighbor, axis, fixed, start, end, sign in (
            ((i, j - 1), 0, ys[j], xs[i], xs[i + 1], 1),
            ((i + 1, j), 1, xs[i + 1], ys[j], ys[j + 1], 1),
            ((i, j + 1), 0, ys[j + 1], xs[i], xs[i + 1], -1),
            ((i - 1, j), 1, xs[i], ys[j], ys[j + 1], -1),
        ):
            if neighbor not in cells:
                lines.setdefault((axis, fixed, sign), []).append((start, end))
    edges = []
    for (axis, fixed, sign), intervals in sorted(lines.items()):
        merged = []
        for start, end in sorted(intervals):
            if merged and start == merged[-1][1]:
                merged[-1] = (merged[-1][0], end)
            else:
                merged.append((start, end))
        for start, end in merged:
            a, b = ((start, fixed), (end, fixed)) if axis == 0 else ((fixed, start), (fixed, end))
            edges.append((a, b) if sign > 0 else (b, a))
    return edges


def add(a, b):
    return (a[0] + b[0], a[1] + b[1])


def sub(a, b):
    return (a[0] - b[0], a[1] - b[1])


def mul(a, scale):
    return (a[0] * scale, a[1] * scale)


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def cross(a, b, c):
    ab, ac = sub(b, a), sub(c, a)
    return ab[0] * ac[1] - ab[1] * ac[0]


def bounds(points):
    return (min(p[0] for p in points), min(p[1] for p in points),
            max(p[0] for p in points), max(p[1] for p in points))


def bounds_overlap(a, b, epsilon=1e-8):
    return not (a[2] + epsilon < b[0] or b[2] + epsilon < a[0]
                or a[3] + epsilon < b[1] or b[3] + epsilon < a[1])


def convex_hull(points):
    points = sorted(set(tuple(p[:2]) for p in points))
    if len(points) <= 2:
        return points
    def half(sequence):
        result = []
        for p in sequence:
            while len(result) > 1 and cross(result[-2], result[-1], p) <= 0:
                result.pop()
            result.append(p)
        return result
    return half(points)[:-1] + half(reversed(points))[:-1]


def segments_intersect(first, second, epsilon=1e-8):
    a, b = first
    c, d = second
    if (max(a[0], b[0]) + epsilon < min(c[0], d[0])
            or max(c[0], d[0]) + epsilon < min(a[0], b[0])
            or max(a[1], b[1]) + epsilon < min(c[1], d[1])
            or max(c[1], d[1]) + epsilon < min(a[1], b[1])):
        return False
    return (cross(a, b, c) * cross(a, b, d) <= epsilon ** 2
            and cross(c, d, a) * cross(c, d, b) <= epsilon ** 2)


def point_inside(point, polygon):
    if len(polygon) < 3:
        return False
    return all(cross(polygon[i - 1], polygon[i], point) >= -1e-8
               for i in range(len(polygon)))


def segments_cross(first, second, epsilon=1e-8):
    """Interior crossing; meeting at a shared datum is not a crossing."""
    a, b = first
    c, d = second
    return (cross(a, b, c) * cross(a, b, d) < -epsilon ** 2
            and cross(c, d, a) * cross(c, d, b) < -epsilon ** 2)


def segment_hits_polygon(segment, polygon, polygon_bounds=None, segment_bounds=None):
    if not polygon or not bounds_overlap(segment_bounds or bounds(segment), polygon_bounds or bounds(polygon)):
        return False
    return (any(point_inside(p, polygon) for p in segment)
            or any(segments_intersect(segment, (polygon[i - 1], polygon[i]))
                   for i in range(len(polygon))))


def polygons_overlap(first, second, first_bounds=None, second_bounds=None):
    if not first or not second:
        return False
    first_bounds = first_bounds or bounds(first)
    second_bounds = second_bounds or bounds(second)
    if not bounds_overlap(first_bounds, second_bounds):
        return False
    return (any(point_inside(p, second) for p in first)
            or any(segment_hits_polygon((first[i - 1], first[i]), second, second_bounds)
                   for i in range(len(first))))


def pair_conflicts(first, second):
    if ('bounds' in first and 'bounds' in second
            and not bounds_overlap(first['bounds'], second['bounds'])):
        return 0
    # Extension/extension crossings are deliberately allowed.
    count = int(polygons_overlap(first['label_box'], second['label_box'],
                                first.get('label_bounds'), second.get('label_bounds')))
    for lines, other in ((first, second), (second, first)):
        count += sum(segment_hits_polygon(s, other['label_box'], other.get('label_bounds'))
                     for s in lines['main'] + lines['extensions'])
        count += sum(segments_cross(a, b)
                     for a in lines['main'][:1] for b in other['extensions'])
    chain = first.get('feature', {}).get('chain')
    shared = []
    if chain is not None and chain == second.get('feature', {}).get('chain') and first['main'] and second['main']:
        shared = [p for p in first['main'][0] if any(math.dist(p, q) < 1e-5 for q in second['main'][0])]

    def main_intersects(i, a, j, b):
        if not segments_intersect(a, b):
            return False
        if shared and i == j == 0:
            direction = sub(a[1], a[0])
            length = math.hypot(*direction)
            direction = mul(direction, 1.0 / length)
            intervals = [(min(dot(p, direction) for p in edge), max(dot(p, direction) for p in edge))
                         for edge in (a, b)]
            if min(end for start, end in intervals) - max(start for start, end in intervals) > 1e-5:
                return True
        for p in shared:
            if ((i > 0 or any(math.dist(p, q) < 1e-5 for q in a))
                    and (j > 0 or any(math.dist(p, q) < 1e-5 for q in b))
                    and abs(cross(*a, p)) < 1e-5 and abs(cross(*b, p)) < 1e-5
                    and bounds_overlap(bounds(a), (*p, *p), 1e-5)
                    and bounds_overlap(bounds(b), (*p, *p), 1e-5)):
                # Consecutive dimensions legitimately share a datum and tick.
                return False
        return True

    count += sum(main_intersects(i, a, j, b)
                 for i, a in enumerate(first['main']) for j, b in enumerate(second['main']))
    return count


def _placement(feature, edge, normal, level, text_size):
    p1, p2 = edge
    vector = sub(p2, p1)
    length = math.hypot(*vector)
    direction = mul(vector, 1.0 / length)
    q1 = add(p1, mul(normal, level - dot(p1, normal)))
    q2 = add(p2, mul(normal, level - dot(p2, normal)))
    label = add(mul(add(q1, q2), 0.5), mul(normal, text_size * 0.8))
    half_width = feature['text_width'] * 0.5 + text_size * 0.15
    half_height = text_size * 0.65
    box = convex_hull([
        add(label, add(mul(direction, x * half_width), mul(normal, y * half_height)))
        for x in (-1, 1) for y in (-1, 1)
    ])
    gap, overshoot, tick = text_size * 0.3, text_size * 0.2, text_size * 0.28
    extensions = [(add(p, mul(normal, gap)), add(q, mul(normal, overshoot)))
                  for p, q in ((p1, q1), (p2, q2))]
    main = [(q1, q2)] + [(sub(q, mul(normal, tick)), add(q, mul(normal, tick)))
                         for q in (q1, q2)]
    main_points = box + [p for segment in main for p in segment]
    return dict(label=label, label_box=box, main=main, extensions=extensions,
                extension_bounds=[bounds(segment) for segment in extensions],
                label_bounds=bounds(box), main_bounds=bounds(main_points),
                bounds=bounds(main_points + [p for segment in extensions for p in segment]),
                direction=direction, offset=level - dot(mul(add(p1, p2), 0.5), normal),
                feature=feature, normal=normal)


def place_dimensions(features, obstacles, text_size, *, refinement_budget=50000):
    """Search uniform perimeter lanes, then improve all placements together.

    Hard conflicts precede distance and grouping preferences in the objective.
    Refinement has a deterministic comparison budget; a complete greedy layout
    is always retained. Dense projections keep every dimension and report conflicts.
    """
    alternatives = []
    obstacle_bounds = [(polygon, bounds(polygon)) for polygon in obstacles if polygon]
    step, clearance = text_size * 1.8, text_size * 1.1
    for feature in features:
        p1, p2 = feature['edges'][0]
        direction = sub(p2, p1)
        length = math.hypot(*direction)
        if length < 1e-8:
            continue
        normal = (-direction[1] / length, direction[0] / length)
        midpoint = mul(add(p1, p2), 0.5)
        preferred_normal = feature.get('outward') or sub(midpoint, feature['center'])
        if dot(preferred_normal, normal) < 0:
            normal = mul(normal, -1)
        choices = []
        for side in (1, -1):
            outward = mul(normal, side)
            edge = max(feature['edges'], key=lambda e: dot(mul(add(*e), 0.5), outward))
            boundary = max(dot(p, outward) for p in feature['perimeter'])
            for lane in range(max(12, min(48, len(features) * 2))):
                placement = _placement(feature, edge, outward, boundary + clearance + lane * step, text_size)
                object_hits = sum(
                    bounds_overlap(placement['main_bounds'], polygon_bounds)
                    and (polygons_overlap(placement['label_box'], polygon, placement['label_bounds'], polygon_bounds)
                         or any(segment_hits_polygon(s, polygon, polygon_bounds) for s in placement['main']))
                    for polygon, polygon_bounds in obstacle_bounds
                )
                # Crossing another object with an extension is a softer penalty:
                # an interior feature sometimes has no unobstructed route out.
                extension_hits = sum(
                    segment_hits_polygon(s, polygon, polygon_bounds, segment_bounds)
                    for s, segment_bounds in zip(placement['extensions'], placement['extension_bounds'])
                    for polygon, polygon_bounds in obstacle_bounds
                )
                placement['object_hits'] = object_hits
                placement['extension_hits'] = extension_hits
                placement['preference'] = placement['offset'] / step + (0.3 if side < 0 else 0)
                placement['side'] = side
                choices.append(placement)
        if feature.get('shortest_exit') and feature.get('chain') is None:
            # Choose the nearest unobstructed exit before resolving annotation
            # conflicts. Otherwise one crossing can send a leader across the model.
            exits = {side: min((c for c in choices if c['side'] == side),
                               key=lambda c: (c['object_hits'], c['offset']))
                     for side in (1, -1)}
            best = min(exits.values(), key=lambda c: (c['object_hits'], c['offset']))
            sides = {side for side, c in exits.items()
                     if c['object_hits'] == best['object_hits']
                     and abs(c['offset'] - best['offset']) <= text_size * 1e-5}
            choices = [c for c in choices if c['side'] in sides]
        if len(features) > 16:
            # Keep nearby clear lanes on both sides without multiplying the
            # search space by every distant lane in a large assembly.
            choices = [c for side in (1, -1)
                       for c in sorted((c for c in choices if c['side'] == side),
                                       key=lambda c: (c['object_hits'], c['extension_hits'], c['preference']))[:12]]
        alternatives.append(choices)

    chains = {}
    for i, choices in enumerate(alternatives):
        key = choices[0]['feature'].get('chain')
        if key is not None:
            chains.setdefault(key, []).append(i)
    for indices in chains.values():
        reference = alternatives[indices[0]][0]['normal']

        def side_choices(i, sign):
            return [c for c in alternatives[i] if dot(c['normal'], reference) * sign > 0]

        def chain_side_score(sign):
            nearest = [min(side_choices(i, sign), key=lambda c: (
                c['object_hits'], c['extension_hits'], c['offset'],
            )) for i in indices]
            return (sum(c['object_hits'] for c in nearest),
                    sum(c['extension_hits'] for c in nearest),
                    sum(c['offset'] for c in nearest), 0 if sign == 1 else 1)

        # Select a common geometric exit before resolving annotation conflicts.
        # A local label conflict must never split a run across opposite sides.
        sign = min((1, -1), key=chain_side_score)
        for i in indices:
            alternatives[i] = side_choices(i, sign)

    conflict_cache = {}

    def conflicts_between(first, second):
        key = tuple(sorted((id(first), id(second))))
        if key not in conflict_cache:
            conflict_cache[key] = pair_conflicts(first, second)
        return conflict_cache[key]

    remaining = None

    class RefinementComplete(Exception):
        pass

    def score(choice, others):
        nonlocal remaining
        if remaining is not None:
            remaining -= max(1, len(others))
            if remaining < 0:
                raise RefinementComplete
        conflicts = sum(conflicts_between(choice, other) for other in others)
        return (choice['object_hits'], conflicts, choice['extension_hits'], choice['preference'])

    # Short dimensions first prevents their extensions crossing a larger outer dimension.
    order = sorted(range(len(alternatives)), key=lambda i: (
        math.dist(*alternatives[i][0]['feature']['edges'][0]),
        alternatives[i][0]['feature']['group'], i,
    ))

    def total_score(chosen):
        values = list(chosen.values())
        return (
            sum(c['object_hits'] for c in values),
            sum(
                conflicts_between(a, b) for i, a in enumerate(values) for b in values[i + 1:]
            ),
            sum(c['extension_hits'] for c in values),
            sum(c['preference'] for c in values),
        )

    best_solution = {}
    for i in order:
        best_solution[i] = min(alternatives[i], key=lambda c: score(c, best_solution.values()))
    remaining = max(0, refinement_budget)
    orders = [order, list(reversed(order)), sorted(order, key=lambda i: (
        alternatives[i][0]['feature']['group'], order.index(i),
    ))]
    def refine():
        nonlocal best_solution
        for restart, order in enumerate(orders):
            chosen = best_solution if restart == 0 else {}
            for i in order:
                if i not in chosen:
                    chosen[i] = min(alternatives[i], key=lambda c: score(c, chosen.values()))
            for _ in range(4):
                changed = False
                for i in order:
                    others = [c for j, c in chosen.items() if j != i]
                    best = min(alternatives[i], key=lambda c: score(c, others))
                    if score(best, others) < score(chosen[i], others):
                        chosen[i] = best
                        changed = True
                if not changed:
                    break
            if total_score(chosen) < total_score(best_solution):
                best_solution = chosen
            if total_score(best_solution)[:2] == (0, 0):
                break
        # Escape local minima that require moving two conflicting dimensions together.
        for _ in range(3):
            improved = False
            for i in range(len(alternatives)):
                for j in range(i + 1, len(alternatives)):
                    if not conflicts_between(best_solution[i], best_solution[j]):
                        continue
                    others = [c for k, c in best_solution.items() if k not in (i, j)]
                    first_choices = sorted(alternatives[i], key=lambda c: score(c, others))[:8]
                    second_choices = sorted(alternatives[j], key=lambda c: score(c, others))[:8]
                    def pair_score(pair):
                        a, b = pair
                        sa, sb = score(a, others), score(b, others)
                        return (sa[0] + sb[0], sa[1] + sb[1] + conflicts_between(a, b),
                                sa[2] + sb[2], sa[3] + sb[3])
                    pair = min(((a, b) for a in first_choices for b in second_choices), key=pair_score)
                    if pair_score(pair) < pair_score((best_solution[i], best_solution[j])):
                        best_solution[i], best_solution[j] = pair
                        improved = True
            if not improved:
                break
    try:
        refine()
    except RefinementComplete:
        pass
    result = [best_solution[i] for i in range(len(alternatives))]
    conflicts = sum(c['object_hits'] for c in result) + sum(
        conflicts_between(a, b) for i, a in enumerate(result) for b in result[i + 1:]
    )
    return result, conflicts
