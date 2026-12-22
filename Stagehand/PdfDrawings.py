import colorsys
import math
import os
import tempfile
import time
import zlib
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import blf
import bpy
from bpy_extras.io_utils import ExportHelper
from mathutils import Matrix, Quaternion, Vector

from . import Connections
from . import DimensionLayout
from .LinkTypes import StagehandLinkType
from .RegistrationUtils import safe_register_class, safe_unregister_class

try:
    import numpy as np
except ImportError:
    np = None


PAGE_WIDTH = 842.0
PAGE_HEIGHT = 595.0
PAGE_MARGIN = 36.0
PAGE_GUTTER = 18.0
TITLE_HEIGHT = 32.0
RENDER_WIDTH = 1200
RENDER_HEIGHT = 850
CAMERA_FIT_MARGIN = 1.65
DIMENSION_FIT_MARGIN = 1.28
DIMENSION_DUPLICATE_TOLERANCE = 0.01
PDF_PROGRESS_METADATA_STEPS = 1
PDF_PROGRESS_WRITE_STEPS = 1
PDF_MAX_CONVERSION_WORKERS = os.cpu_count() or 1
PDF_RENDER_ENGINE_CANDIDATES = ("BLENDER_WORKBENCH", "BLENDER_EEVEE_NEXT", "BLENDER_EEVEE", "BLENDER_RENDER")
PDF_FALLBACK_EEVEE_TAA_RENDER_SAMPLES = 4
PDF_USE_FREESTYLE = False
STRUCTURE_HORIZONTAL_TAG = "structure-horizontal"
STRUCTURE_VERTICAL_TAG = "structure-vertical"
STAGE_DECK_THICKNESS_BY_TAG = {
    "sixtema-stage-deck": 0.085,
    "selvoline-stage-deck": 0.025,
}
WHITE = (1.0, 1.0, 1.0)
BLACK = (0.0, 0.0, 0.0)
OPAQUE_WHITE = (1.0, 1.0, 1.0, 1.0)
PDF_LINE_COLOR = BLACK
PDF_DIMENSION_COLOR = (0.0, 0.0, 1.0, 1.0)
PDF_TRUSS_COLORS = (
    (0.05, 0.42, 0.95),
    (0.95, 0.22, 0.08),
    (0.04, 0.72, 0.35),
    (0.62, 0.20, 0.92),
    (1.00, 0.67, 0.02),
    (0.00, 0.74, 0.84),
    (0.95, 0.10, 0.51),
    (0.58, 0.75, 0.04),
    (0.58, 0.28, 0.08),
    (0.16, 0.18, 0.65),
)
PDF_STRUCTURE_DIMENSION_COLORS = (
    PDF_DIMENSION_COLOR,
    (0.0, 0.32, 0.08, 1.0),
    (0.65, 0.025, 0.015, 1.0),
    (0.32, 0.04, 0.55, 1.0),
    (0.0, 0.28, 0.38, 1.0),
    (0.50, 0.18, 0.0, 1.0),
)
# Workbench outlines use quarter-opacity contributions from adjacent pixels.
# Compensate neutral ink only; keep colored dimension pixels unchanged.
PDF_WORKBENCH_OUTLINE_INK_GAIN = 4.0
PDF_NEUTRAL_COLOR_TOLERANCE = 1.0 / 255.0


class _PdfPhaseProfiler:
    def __init__(self):
        self.phases = OrderedDict()
        self.counts = OrderedDict()
        self.view_timings = []
        self.structure_timings = []

    def record(self, name, duration):
        self.phases[name] = self.phases.get(name, 0.0) + duration

    def record_since(self, name, started_at):
        self.record(name, time.perf_counter() - started_at)

    def count(self, name, amount=1):
        self.counts[name] = self.counts.get(name, 0) + amount

    def record_view(self, label, duration):
        self.view_timings.append((label, duration))

    def record_structure(self, label, duration):
        self.structure_timings.append((label, duration))

    def summary(self, limit=12):
        if not self.phases:
            return "no phase data"

        ordered_phases = sorted(
            self.phases.items(),
            key=lambda item: item[1],
            reverse=True,
        )
        return ", ".join(
            f"{name} {duration:.1f}s"
            for name, duration in ordered_phases[:limit]
        )

    def count_summary(self):
        if not self.counts:
            return "no count data"

        return ", ".join(
            f"{name} {count}"
            for name, count in self.counts.items()
        )

    def slow_view_summary(self, limit=6):
        if not self.view_timings:
            return "no view data"

        slow_views = sorted(
            self.view_timings,
            key=lambda item: item[1],
            reverse=True,
        )
        return ", ".join(
            f"{label} {duration:.1f}s"
            for label, duration in slow_views[:limit]
        )

    def slow_structure_summary(self, limit=6):
        if not self.structure_timings:
            return "no structure data"

        slow_structures = sorted(
            self.structure_timings,
            key=lambda item: item[1],
            reverse=True,
        )
        return ", ".join(
            f"{label} {duration:.1f}s"
            for label, duration in slow_structures[:limit]
        )


class _CursorProgressOverlay:
    def __init__(self, context):
        self.window_manager = context.window_manager
        self.message = None
        self.mouse_x = 24
        self.mouse_y = 72
        self.draw_handler = None

    def begin(self):
        if self.draw_handler is not None:
            return

        self.draw_handler = bpy.types.SpaceView3D.draw_handler_add(
            self._draw,
            (),
            'WINDOW',
            'POST_PIXEL',
        )
        self._redraw_windows()

    def set_message(self, message):
        self.message = message
        self._redraw_windows()

    def update_mouse(self, event):
        if not hasattr(event, "mouse_region_x") or not hasattr(event, "mouse_region_y"):
            return

        if event.mouse_region_x < 0 or event.mouse_region_y < 0:
            return

        self.mouse_x = event.mouse_region_x
        self.mouse_y = event.mouse_region_y
        self._redraw_windows()

    def finish(self):
        if self.draw_handler is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self.draw_handler, 'WINDOW')
            self.draw_handler = None

        self.message = None
        self._redraw_windows()

    def _draw(self):
        if not self.message:
            return

        font_id = 0
        x = self.mouse_x + 28
        y = max(18, self.mouse_y - 18)

        try:
            blf.size(font_id, 13)
        except TypeError:
            blf.size(font_id, 13, 72)

        blf.position(font_id, x + 1, y - 1, 0)
        blf.color(font_id, 0.0, 0.0, 0.0, 0.85)
        blf.draw(font_id, self.message)
        blf.position(font_id, x, y, 0)
        blf.color(font_id, 1.0, 1.0, 1.0, 1.0)
        blf.draw(font_id, self.message)

    def _redraw_windows(self):
        if self.window_manager is None:
            return

        for window in getattr(self.window_manager, "windows", []):
            screen = getattr(window, "screen", None)
            if screen is None:
                continue

            for area in screen.areas:
                if area.type == 'VIEW_3D':
                    area.tag_redraw()


class _ProgressReporter:
    def __init__(self, context, total_steps):
        self.window_manager = context.window_manager
        self.workspace = getattr(context, "workspace", None)
        self.overlay = _CursorProgressOverlay(context)
        self.total_steps = max(1, total_steps)
        self.current_step = 0
        self.active = False

    def begin(self, message=None):
        if self.window_manager is None:
            return

        self.window_manager.progress_begin(0, self.total_steps)
        self.active = True
        self.overlay.begin()
        self.set_message(message)

    def advance(self, steps=1, message=None):
        if not self.active:
            return

        self.current_step = min(self.total_steps, self.current_step + steps)
        self.window_manager.progress_update(self.current_step)
        self.set_message(message)

    def set_message(self, message):
        if not self.active:
            return

        progress = (self.current_step / self.total_steps) * 100.0
        status = f"{message} ({progress:.0f}%)" if message else None
        if self.workspace is not None and hasattr(self.workspace, "status_text_set"):
            self.workspace.status_text_set(status)

        self.overlay.set_message(status)
        self._redraw_windows()

    def update_mouse(self, event):
        self.overlay.update_mouse(event)

    def finish(self):
        if not self.active:
            return

        if self.workspace is not None and hasattr(self.workspace, "status_text_set"):
            self.workspace.status_text_set(None)
        self.window_manager.progress_end()
        self.overlay.finish()
        self.active = False

    def _redraw_windows(self):
        if self.window_manager is None:
            return

        for window in getattr(self.window_manager, "windows", []):
            screen = getattr(window, "screen", None)
            if screen is None:
                continue

            for area in screen.areas:
                area.tag_redraw()


def _project_name():
    blend_path = bpy.data.filepath
    if blend_path:
        return Path(blend_path).stem

    return "Stagehand PDF Drawings"


def _pdf_filename_for_project(project_name):
    sanitized = "".join(
        character if character.isalnum() or character in (" ", "-", "_") else "_"
        for character in project_name
    ).strip()
    sanitized = "_".join(sanitized.split())
    return f"{sanitized or 'stagehand_pdf_drawings'}.pdf"


def _visible_mesh_objects(context):
    return [
        obj
        for obj in context.scene.objects
        if obj.type == 'MESH' and obj.visible_get()
    ]


def _object_tags(obj):
    stagehand = getattr(obj, "stagehand", None)
    if stagehand is None or not getattr(stagehand, "is_stagehand_object", False):
        return []

    return [tag.value.strip().lower() for tag in stagehand.tags if tag.value.strip()]


def _has_tag(obj, tag_name):
    tag_name = tag_name.lower()
    return tag_name in _object_tags(obj)


def _is_special_truss_object(obj):
    if _has_tag(obj, "truss-special"):
        return True
    stagehand = getattr(obj, "stagehand", None)
    if stagehand is None or not getattr(stagehand, "is_stagehand_object", False):
        return False
    # Existing .blend instances may still carry the old catalogue tags.
    from . import LoadCatalogue

    asset = LoadCatalogue.CATALOGUE_BY_ID.get(int(getattr(stagehand, "asset_id", 0)), {})
    return any(str(tag).strip().lower() == "truss-special" for tag in asset.get("tags", ()))


def _stagehand_catalogue_name(obj):
    stagehand = getattr(obj, "stagehand", None)
    if stagehand is not None and getattr(stagehand, "is_stagehand_object", False):
        return str(getattr(stagehand, "catalogueName", "")).strip()

    return ""


def _is_structure_object(obj):
    return _has_tag(obj, "structure") or _is_truss_object(obj) or _is_layher_object(obj)


def _is_truss_object(obj):
    stagehand = getattr(obj, "stagehand", None)
    if stagehand is None or not getattr(stagehand, "is_stagehand_object", False):
        return False

    return _has_tag(obj, "truss")


def _is_layher_object(obj):
    return _has_tag(obj, "layher") or "layher" in _stagehand_catalogue_name(obj).lower() or "layher" in obj.name_full.lower()


def _structure_kind(obj):
    if _is_layher_object(obj):
        return "layher"
    if _is_truss_object(obj):
        return "truss"
    return None


def _is_structure_joint_object(obj):
    return _has_tag(obj, "structure-joint")


def _is_truss_joint_object(obj):
    return _is_truss_object(obj) and _is_structure_joint_object(obj)


def _object_bounds(objects):
    min_corner = Vector((math.inf, math.inf, math.inf))
    max_corner = Vector((-math.inf, -math.inf, -math.inf))

    for obj in objects:
        for corner in obj.bound_box:
            world_corner = obj.matrix_world @ Vector(corner)
            min_corner.x = min(min_corner.x, world_corner.x)
            min_corner.y = min(min_corner.y, world_corner.y)
            min_corner.z = min(min_corner.z, world_corner.z)
            max_corner.x = max(max_corner.x, world_corner.x)
            max_corner.y = max(max_corner.y, world_corner.y)
            max_corner.z = max(max_corner.z, world_corner.z)

    center = (min_corner + max_corner) * 0.5
    dimensions = max_corner - min_corner
    return center, dimensions


def _world_box(objects):
    min_corner = Vector((math.inf, math.inf, math.inf))
    max_corner = Vector((-math.inf, -math.inf, -math.inf))

    for obj in objects:
        for corner in obj.bound_box:
            world_corner = obj.matrix_world @ Vector(corner)
            min_corner.x = min(min_corner.x, world_corner.x)
            min_corner.y = min(min_corner.y, world_corner.y)
            min_corner.z = min(min_corner.z, world_corner.z)
            max_corner.x = max(max_corner.x, world_corner.x)
            max_corner.y = max(max_corner.y, world_corner.y)
            max_corner.z = max(max_corner.z, world_corner.z)

    return min_corner, max_corner


def _segment_local_box(segment_objects, rotation=None):
    if rotation is None:
        rotation = Matrix.Identity(3)
    inverse_rotation = rotation.inverted()
    origin = segment_objects[0].matrix_world.translation
    min_corner = Vector((math.inf, math.inf, math.inf))
    max_corner = Vector((-math.inf, -math.inf, -math.inf))

    for obj in segment_objects:
        for corner in obj.bound_box:
            world_corner = obj.matrix_world @ Vector(corner)
            local_corner = inverse_rotation @ (world_corner - origin)
            min_corner.x = min(min_corner.x, local_corner.x)
            min_corner.y = min(min_corner.y, local_corner.y)
            min_corner.z = min(min_corner.z, local_corner.z)
            max_corner.x = max(max_corner.x, local_corner.x)
            max_corner.y = max(max_corner.y, local_corner.y)
            max_corner.z = max(max_corner.z, local_corner.z)

    return {
        "dimensions": max_corner - min_corner,
        "min_corner": min_corner,
        "max_corner": max_corner,
        "rotation": rotation,
        "origin": origin,
    }


def _object_local_z_length(obj):
    local_z_values = [corner[2] for corner in obj.bound_box]
    if not local_z_values:
        return 0.0

    return max(local_z_values) - min(local_z_values)


def _object_local_z_world_axis(obj):
    if _object_local_z_length(obj) <= 0.000001:
        return None

    world_axis = obj.matrix_world.to_quaternion() @ Vector((0.0, 0.0, 1.0))
    if world_axis.length_squared <= 0.000001:
        return None

    return world_axis.normalized()


def _matrix_from_axes(x_axis, y_axis, z_axis):
    return Matrix((
        (x_axis.x, y_axis.x, z_axis.x),
        (x_axis.y, y_axis.y, z_axis.y),
        (x_axis.z, y_axis.z, z_axis.z),
    ))


def _nearest_cardinal_orientation_quaternion(orientation):
    cardinal_axes = (
        Vector((1.0, 0.0, 0.0)),
        Vector((-1.0, 0.0, 0.0)),
        Vector((0.0, 1.0, 0.0)),
        Vector((0.0, -1.0, 0.0)),
        Vector((0.0, 0.0, 1.0)),
        Vector((0.0, 0.0, -1.0)),
    )
    world_axes = (
        orientation @ Vector((1.0, 0.0, 0.0)),
        orientation @ Vector((0.0, 1.0, 0.0)),
        orientation @ Vector((0.0, 0.0, 1.0)),
    )
    best_axes = None
    best_score = -math.inf

    for x_axis in cardinal_axes:
        for y_axis in cardinal_axes:
            if abs(x_axis.dot(y_axis)) > 0.0001:
                continue

            z_axis = x_axis.cross(y_axis)
            if z_axis.length_squared <= 0.0001:
                continue

            target_axes = (x_axis, y_axis, z_axis.normalized())
            score = sum(world_axis.dot(target_axis) for world_axis, target_axis in zip(world_axes, target_axes))
            if score > best_score:
                best_score = score
                best_axes = target_axes

    if best_axes is None:
        return Quaternion()

    return _matrix_from_axes(*best_axes).to_quaternion()


def _structure_rotation(objects):
    if not objects:
        return Matrix.Identity(3)

    # Braces have an intrinsic slope: their orientation is not the frame's
    # orientation. Prefer the members explicitly identifying the frame axes.
    axis_members = [obj for obj in objects
                    if _has_tag(obj, STRUCTURE_HORIZONTAL_TAG) or _has_tag(obj, STRUCTURE_VERTICAL_TAG)]
    reference_objects = axis_members or objects
    reference_orientation = None
    fallback_orientation = None
    best_horizontal_score = 0.0
    for obj in reference_objects:
        orientation = obj.matrix_world.to_quaternion()
        world_axis = _object_local_z_world_axis(obj)
        if world_axis is None:
            continue

        if fallback_orientation is None:
            fallback_orientation = orientation

        axis_length = _object_local_z_length(obj)
        horizontal_score = axis_length * math.hypot(world_axis.x, world_axis.y)
        if horizontal_score > best_horizontal_score:
            best_horizontal_score = horizontal_score
            reference_orientation = orientation

    if reference_orientation is None or best_horizontal_score <= 0.0001:
        reference_orientation = fallback_orientation
    if reference_orientation is None:
        return Matrix.Identity(3)

    snapped_orientation = _nearest_cardinal_orientation_quaternion(reference_orientation)
    correction = snapped_orientation @ reference_orientation.inverted()
    return correction.inverted().to_matrix()


def _object_uid(obj):
    return Connections.get_object_uid(obj)


def _connected_structure_neighbors(obj, visible_structure_uids, structure_kind=None):
    neighbors = []

    for _link_index, other_obj, _other_link_index, _other_link in Connections.iter_connected_links(obj):
        other_uid = _object_uid(other_obj)
        if other_uid not in visible_structure_uids or not _is_structure_object(other_obj):
            continue
        if structure_kind is not None and _structure_kind(other_obj) != structure_kind:
            continue

        neighbors.append(other_obj)

    return neighbors


def _connected_truss_neighbors(obj, visible_truss_uids):
    neighbors = []

    for other_obj in _connected_structure_neighbors(obj, visible_truss_uids, "truss"):
        if _is_truss_object(other_obj):
            neighbors.append(other_obj)

    return neighbors


def _segment_key(objects):
    return tuple(sorted(_object_uid(obj) for obj in objects))


class _StructureSegment(list):
    def __init__(self, objects, quote_axis=None, quote_end_offset=0.0, is_overall=False, is_individual_truss=False):
        super().__init__(objects)
        self.quote_axis = quote_axis
        self.quote_end_offset = quote_end_offset
        self.is_overall = is_overall
        self.is_individual_truss = is_individual_truss


def _with_truss_dimension_chains(segments, objects, rotation):
    if any(not _is_truss_object(obj) for obj in objects):
        return segments
    by_uid = {_object_uid(obj): obj for obj in objects}
    visible_uids = set(by_uid)
    neighbors = {uid: {_object_uid(other) for other in _connected_truss_neighbors(obj, visible_uids)}
                 for uid, obj in by_uid.items()}
    member_axes = {uid: _truss_quote_axis([obj], rotation) for uid, obj in by_uid.items()
                   if not _is_truss_joint_object(obj)}
    chains = {}
    for axis in ("X", "Y", "Z"):
        unvisited = {uid for uid, obj in by_uid.items()
                     if member_axes.get(uid) == axis or _is_truss_joint_object(obj)}
        while unvisited:
            start = min(unvisited)
            pending, component = [start], set()
            while pending:
                uid = pending.pop()
                if uid not in unvisited:
                    continue
                unvisited.remove(uid)
                component.add(uid)
                pending.extend(neighbors[uid] & unvisited)
            key = (axis, tuple(sorted(component)))
            for uid in component:
                chains[(uid, axis)] = key
    result = []
    for segment in segments:
        if not isinstance(segment, _StructureSegment):
            segment = _StructureSegment(segment)
        axis = segment.quote_axis or _truss_quote_axis(segment, rotation)
        segment.dimension_chain = chains.get((_object_uid(segment[0]), axis))
        result.append(segment)
    return result


def _build_truss_segments(truss_objects, individual_truss_dimensions=False):
    regular_objects = [obj for obj in truss_objects if not _is_special_truss_object(obj)]
    if len(regular_objects) != len(truss_objects):
        # A curved member is a boundary, not a metre of straight truss or a
        # bridge between the straight components on either side of the curve.
        return [segment for group in _connected_truss_groups(regular_objects)
                for segment in _build_truss_segments(group, individual_truss_dimensions)]
    visible_truss_uids = {_object_uid(obj) for obj in truss_objects}
    truss_joint_objects = [obj for obj in truss_objects if _is_truss_joint_object(obj)]
    structure_rotation = _structure_rotation(truss_objects)
    segments = []
    for joint in truss_joint_objects:
        axes = {
            _truss_quote_axis([neighbor], structure_rotation)
            for neighbor in _connected_truss_neighbors(joint, visible_truss_uids)
            if not _is_truss_joint_object(neighbor)
        }
        axes.discard(None)
        if axes:
            segments.extend(
                _StructureSegment([joint], quote_axis=axis)
                for axis in sorted(axes)
            )
        else:
            segments.append([joint])
    if individual_truss_dimensions:
        segments.extend(_StructureSegment([obj], is_individual_truss=True)
                        for obj in truss_objects if not _is_truss_joint_object(obj))
        return _with_truss_dimension_chains(segments, truss_objects, structure_rotation)
    seen_segments = set()

    for obj in truss_joint_objects:
        seen_segments.add((_object_uid(obj),))

    for start_obj in truss_joint_objects:
        start_uid = _object_uid(start_obj)
        for neighbor in _connected_truss_neighbors(start_obj, visible_truss_uids):
            path = [start_obj, neighbor]
            previous_uid = start_uid
            current_obj = neighbor
            visited = {start_uid}

            while current_obj is not None:
                current_uid = _object_uid(current_obj)
                if current_uid in visited:
                    break

                visited.add(current_uid)

                if _is_truss_joint_object(current_obj):
                    segment = [obj for obj in path if not _is_truss_joint_object(obj)]
                    key = _segment_key(segment)
                    if segment and key not in seen_segments:
                        seen_segments.add(key)
                        segments.append(segment)
                    break

                next_objects = [
                    obj
                    for obj in _connected_truss_neighbors(current_obj, visible_truss_uids)
                    if _object_uid(obj) != previous_uid
                ]

                if not next_objects:
                    segment = [obj for obj in path if not _is_truss_joint_object(obj)]
                    key = _segment_key(segment)
                    if segment and key not in seen_segments:
                        seen_segments.add(key)
                        segments.append(segment)
                    break

                previous_uid = current_uid
                current_obj = next_objects[0]
                path.append(current_obj)

    if not segments and truss_objects:
        segments.append(list(truss_objects))

    return _with_truss_dimension_chains(segments, truss_objects, structure_rotation)


def _object_cardinal_axis(obj, structure_rotation, threshold=0.82):
    local_min = Vector((math.inf, math.inf, math.inf))
    local_max = Vector((-math.inf, -math.inf, -math.inf))

    for corner in obj.bound_box:
        corner = Vector(corner)
        local_min.x = min(local_min.x, corner.x)
        local_min.y = min(local_min.y, corner.y)
        local_min.z = min(local_min.z, corner.z)
        local_max.x = max(local_max.x, corner.x)
        local_max.y = max(local_max.y, corner.y)
        local_max.z = max(local_max.z, corner.z)

    dimensions = local_max - local_min
    local_axis_index = max(range(3), key=lambda index: dimensions[index])
    local_axis = Vector((
        1.0 if local_axis_index == 0 else 0.0,
        1.0 if local_axis_index == 1 else 0.0,
        1.0 if local_axis_index == 2 else 0.0,
    ))
    world_axis = obj.matrix_world.to_quaternion().to_matrix() @ local_axis
    if world_axis.length_squared <= 0.000001:
        return None

    structure_axis = structure_rotation.inverted() @ world_axis.normalized()
    axis_index = max(range(3), key=lambda index: abs(structure_axis[index]))
    if abs(structure_axis[axis_index]) < threshold:
        return None

    return ("X", "Y", "Z")[axis_index]


def _layher_quote_axis(obj, structure_rotation):
    is_horizontal = _has_tag(obj, STRUCTURE_HORIZONTAL_TAG)
    is_vertical = _has_tag(obj, STRUCTURE_VERTICAL_TAG)
    if not is_horizontal and not is_vertical:
        return None

    axis = _object_cardinal_axis(obj, structure_rotation)
    if is_horizontal:
        return axis if axis in {"X", "Y"} else None
    if is_vertical:
        return "Z" if axis == "Z" else None

    return None


def _truss_quote_axis(segment_objects, structure_rotation):
    axis_objects = [obj for obj in segment_objects if not _is_truss_joint_object(obj)]
    if not axis_objects:
        axis_objects = list(segment_objects)

    axes = []
    for obj in axis_objects:
        world_axis = _object_local_z_world_axis(obj)
        if world_axis is None:
            continue

        structure_axis = structure_rotation.inverted() @ world_axis
        axis_index = max(range(3), key=lambda index: abs(structure_axis[index]))
        axes.append(("X", "Y", "Z")[axis_index])

    if not axes:
        return None

    return max(("X", "Y", "Z"), key=lambda axis: axes.count(axis))


def _build_layher_segments(layher_objects):
    if not layher_objects:
        return []

    visible_layher_uids = {_object_uid(obj) for obj in layher_objects}
    object_by_uid = {_object_uid(obj): obj for obj in layher_objects}
    structure_rotation = _structure_rotation(layher_objects)
    axis_by_uid = {
        _object_uid(obj): _layher_quote_axis(obj, structure_rotation)
        for obj in layher_objects
    }
    neighbors_by_uid = {
        _object_uid(obj): [
            _object_uid(neighbor)
            for neighbor in _connected_structure_neighbors(obj, visible_layher_uids, "layher")
        ]
        for obj in layher_objects
    }
    segments = []
    seen_segments = set()

    for axis in ("X", "Y", "Z"):
        axis_uids = {uid for uid, object_axis in axis_by_uid.items() if object_axis == axis}
        if not axis_uids:
            continue

        connector_uids = set()
        for uid, object_axis in axis_by_uid.items():
            if object_axis is None or object_axis == axis:
                continue

            connected_axis_count = sum(1 for neighbor_uid in neighbors_by_uid[uid] if neighbor_uid in axis_uids)
            if axis in {"X", "Y"}:
                if object_axis == "Z" and connected_axis_count >= 1:
                    connector_uids.add(uid)
            elif connected_axis_count >= 2:
                connector_uids.add(uid)

        graph = {uid: set() for uid in axis_uids | connector_uids}

        for uid in axis_uids:
            for neighbor_uid in neighbors_by_uid[uid]:
                if neighbor_uid in axis_uids or neighbor_uid in connector_uids:
                    graph[uid].add(neighbor_uid)
                    graph.setdefault(neighbor_uid, set()).add(uid)

        unvisited = set(axis_uids)
        while unvisited:
            start_uid = min(unvisited)
            pending = [start_uid]
            component_uids = set()
            unvisited.remove(start_uid)

            while pending:
                current_uid = pending.pop()
                component_uids.add(current_uid)

                for neighbor_uid in graph.get(current_uid, ()):
                    if neighbor_uid in component_uids:
                        continue

                    if neighbor_uid in axis_uids and neighbor_uid in unvisited:
                        unvisited.remove(neighbor_uid)
                    pending.append(neighbor_uid)

            key = tuple(sorted(component_uids))
            if key in seen_segments:
                continue

            seen_segments.add(key)
            segments.append(_StructureSegment([object_by_uid[uid] for uid in sorted(component_uids)], axis))

    return segments


def _build_tagged_axis_segments(structure_objects):
    horizontal_objects = [
        obj for obj in structure_objects
        if _has_tag(obj, STRUCTURE_HORIZONTAL_TAG)
    ]
    vertical_objects = [
        obj for obj in structure_objects
        if _has_tag(obj, STRUCTURE_VERTICAL_TAG)
    ]
    if not horizontal_objects and not vertical_objects:
        return None

    deck_thickness = max(
        (
            thickness
            for obj in horizontal_objects
            for tag, thickness in STAGE_DECK_THICKNESS_BY_TAG.items()
            if _has_tag(obj, tag)
        ),
        default=0.0,
    )
    segments = []
    if horizontal_objects:
        segments.append(_StructureSegment(horizontal_objects, "X"))
        segments.append(_StructureSegment(horizontal_objects, "Y"))
    if vertical_objects:
        segments.append(_StructureSegment(
            vertical_objects,
            "Z",
            quote_end_offset=deck_thickness,
        ))

    return segments


@Connections.database_transaction()
def _build_structure_segments(structure_objects, individual_truss_dimensions=False):
    structure_kind = _structure_kind(structure_objects[0]) if structure_objects else None
    if structure_kind == "layher":
        return _build_layher_segments(structure_objects)
    if structure_kind == "truss" and any(_is_special_truss_object(obj) for obj in structure_objects):
        return _build_truss_segments(structure_objects, individual_truss_dimensions)

    tagged_axis_segments = _build_tagged_axis_segments(structure_objects)
    if tagged_axis_segments is not None:
        return tagged_axis_segments

    return _build_truss_segments(
        structure_objects,
        individual_truss_dimensions=individual_truss_dimensions and structure_kind == "truss",
    )


def _connected_truss_groups(truss_objects):
    truss_by_uid = {_object_uid(obj): obj for obj in truss_objects}
    unvisited = set(truss_by_uid)
    groups = []

    while unvisited:
        start_uid = min(unvisited)
        stack = [truss_by_uid[start_uid]]
        group = []
        unvisited.remove(start_uid)

        while stack:
            obj = stack.pop()
            group.append(obj)

            for neighbor in _connected_truss_neighbors(obj, set(truss_by_uid)):
                neighbor_uid = _object_uid(neighbor)
                if neighbor_uid in unvisited:
                    unvisited.remove(neighbor_uid)
                    stack.append(neighbor)

        groups.append(sorted(group, key=lambda obj: obj.name_full))

    return groups


@Connections.database_transaction()
def _connected_structure_groups(structure_objects):
    structures_by_uid = {_object_uid(obj): obj for obj in structure_objects}
    unvisited = set(structures_by_uid)
    groups = []

    while unvisited:
        start_uid = min(unvisited)
        start_obj = structures_by_uid[start_uid]
        structure_kind = _structure_kind(start_obj)
        stack = [start_obj]
        group = []
        unvisited.remove(start_uid)

        while stack:
            obj = stack.pop()
            group.append(obj)

            for neighbor in _connected_structure_neighbors(obj, set(structures_by_uid), structure_kind):
                neighbor_uid = _object_uid(neighbor)
                if neighbor_uid in unvisited:
                    unvisited.remove(neighbor_uid)
                    stack.append(neighbor)

        groups.append(sorted(group, key=lambda obj: obj.name_full))

    return groups


def _structure_collection_name(objects, fallback):
    if not objects:
        return fallback

    common_collection_names = None
    for obj in objects:
        collection_names = {
            collection.name
            for collection in getattr(obj, "users_collection", ())
            if getattr(collection, "name", "")
        }
        if common_collection_names is None:
            common_collection_names = collection_names
        else:
            common_collection_names &= collection_names

    if common_collection_names:
        return sorted(common_collection_names, key=str.casefold)[0]

    for obj in objects:
        for collection in getattr(obj, "users_collection", ()):
            collection_name = getattr(collection, "name", "")
            if collection_name:
                return collection_name

    return fallback


def _projected_bounds(objects, camera_rotation):
    min_corner = Vector((math.inf, math.inf, math.inf))
    max_corner = Vector((-math.inf, -math.inf, -math.inf))
    world_to_camera_rotation = camera_rotation.inverted()

    for obj in objects:
        for corner in obj.bound_box:
            projected = world_to_camera_rotation @ (obj.matrix_world @ Vector(corner))
            min_corner.x = min(min_corner.x, projected.x)
            min_corner.y = min(min_corner.y, projected.y)
            min_corner.z = min(min_corner.z, projected.z)
            max_corner.x = max(max_corner.x, projected.x)
            max_corner.y = max(max_corner.y, projected.y)
            max_corner.z = max(max_corner.z, projected.z)

    return max_corner - min_corner


def _projected_box(objects, camera_rotation):
    min_corner = Vector((math.inf, math.inf, math.inf))
    max_corner = Vector((-math.inf, -math.inf, -math.inf))
    world_to_camera_rotation = camera_rotation.inverted()

    for obj in objects:
        for corner in obj.bound_box:
            projected = world_to_camera_rotation @ (obj.matrix_world @ Vector(corner))
            min_corner.x = min(min_corner.x, projected.x)
            min_corner.y = min(min_corner.y, projected.y)
            min_corner.z = min(min_corner.z, projected.z)
            max_corner.x = max(max_corner.x, projected.x)
            max_corner.y = max(max_corner.y, projected.y)
            max_corner.z = max(max_corner.z, projected.z)

    return min_corner, max_corner


def _camera_rotation_from_direction(direction, up):
    direction = direction.normalized()
    base_quaternion = direction.to_track_quat('-Z', 'Y')
    axis = direction
    desired_up = up - (axis * up.dot(axis))
    camera_up = base_quaternion @ Vector((0.0, 1.0, 0.0))
    current_up = camera_up - (axis * camera_up.dot(axis))

    if desired_up.length_squared <= 0.000001 or current_up.length_squared <= 0.000001:
        return base_quaternion.to_euler()

    desired_up.normalize()
    current_up.normalize()
    roll = math.atan2(axis.dot(current_up.cross(desired_up)), current_up.dot(desired_up))
    return (Quaternion(axis, roll) @ base_quaternion).to_euler()


def _view_direction_and_up(view_name, structure_rotation):
    direction, up = {
        "Front": (Vector((0.0, 1.0, 0.0)), Vector((0.0, 0.0, 1.0))),
        "Left": (Vector((-1.0, 0.0, 0.0)), Vector((0.0, 0.0, 1.0))),
        "Top": (Vector((0.0, 0.0, -1.0)), Vector((0.0, 1.0, 0.0))),
        "Iso": (Vector((-1.0, 1.0, -0.75)), Vector((0.0, 0.0, 1.0))),
    }[view_name]

    return structure_rotation @ direction, structure_rotation @ up


def _fit_camera_to_projected_objects(scene, camera, objects, view_center, padding=1.16):
    if not objects:
        return False, view_center

    camera_rotation = camera.rotation_euler.to_matrix()
    min_corner, max_corner = _projected_box(objects, camera_rotation)
    dimensions = max_corner - min_corner
    if not all(math.isfinite(value) for value in (dimensions.x, dimensions.y)):
        return False, view_center

    frame = camera.data.view_frame(scene=scene)
    frame_width = max(p.x for p in frame) - min(p.x for p in frame)
    frame_height = max(p.y for p in frame) - min(p.y for p in frame)
    # Blender's ortho_scale follows sensor fit, not always the frame height.
    fit_ratio = max(dimensions.x / max(frame_width, 1e-6), dimensions.y / max(frame_height, 1e-6))
    required_scale = camera.data.ortho_scale * max(1.0, fit_ratio * padding)
    projected_center = (min_corner + max_corner) * 0.5
    world_to_camera_rotation = camera_rotation.inverted()
    view_center_projected = world_to_camera_rotation @ view_center
    new_view_center_projected = Vector((projected_center.x, projected_center.y, view_center_projected.z))
    new_view_center = camera_rotation @ new_view_center_projected
    new_camera_location = new_view_center + (camera.location - view_center)
    scale_changed = abs(required_scale - camera.data.ortho_scale) > 0.0001
    location_changed = (new_camera_location - camera.location).length > 0.0001

    camera.location = new_camera_location
    camera.data.ortho_scale = required_scale
    return scale_changed or location_changed, new_view_center


def _set_camera_view(scene, camera, center, objects, view_direction, view_up):
    direction = view_direction.normalized()
    camera_rotation = _camera_rotation_from_direction(direction, view_up)
    projected_dimensions = _projected_bounds(objects, camera_rotation.to_matrix())
    max_dimension = max(projected_dimensions.x, projected_dimensions.y, projected_dimensions.z, 0.1)
    distance = max_dimension * 4.0
    render = scene.render
    frame_aspect = render.resolution_x / max(render.resolution_y, 1)
    required_width_scale = projected_dimensions.x / frame_aspect
    required_height_scale = projected_dimensions.y

    camera.location = center - (direction * distance)
    camera.rotation_euler = camera_rotation
    camera.data.type = 'ORTHO'
    camera.data.ortho_scale = max(required_width_scale, required_height_scale, 0.5) * CAMERA_FIT_MARGIN


def _expand_camera_for_dimensions(scene, camera):
    camera.data.ortho_scale *= DIMENSION_FIT_MARGIN


def _camera_point(camera_rotation, center, point):
    return camera_rotation.inverted() @ (point - center)


def _same_projected_point(point_a, point_b, tolerance):
    return abs(point_a.x - point_b.x) <= tolerance and abs(point_a.y - point_b.y) <= tolerance


def _same_projected_dimension(axis_dimension, other_dimension, tolerance):
    if abs(axis_dimension["value"] - other_dimension["value"]) > tolerance:
        return False

    p1, p2 = axis_dimension.get("centerline", (axis_dimension["p1"], axis_dimension["p2"]))
    other_p1, other_p2 = other_dimension.get("centerline", (other_dimension["p1"], other_dimension["p2"]))
    return (
        _same_projected_point(p1, other_p1, tolerance)
        and _same_projected_point(p2, other_p2, tolerance)
    ) or (
        _same_projected_point(p1, other_p2, tolerance)
        and _same_projected_point(p2, other_p1, tolerance)
    )


def _dimension_axis_vector(axis):
    return {
        "X": Vector((1.0, 0.0, 0.0)),
        "Y": Vector((0.0, 1.0, 0.0)),
        "Z": Vector((0.0, 0.0, 1.0)),
    }[axis]


def _dimension_axis_is_visible(axis, view_name, structure_rotation):
    view_direction, _view_up = _view_direction_and_up(view_name, structure_rotation)
    world_axis = structure_rotation @ _dimension_axis_vector(axis)
    if world_axis.length_squared <= 0.000001:
        return False

    return abs(world_axis.normalized().dot(view_direction.normalized())) < 0.97


def _local_point_for_structure(point, origin, structure_rotation):
    return structure_rotation.inverted() @ (point - origin)


def _layher_center_span(segment_objects, axis, structure_rotation, origin):
    if axis not in {"X", "Y"}:
        return None

    axis_index = {"X": 0, "Y": 1}[axis]
    vertical_positions = []
    for obj in segment_objects:
        if not _has_tag(obj, STRUCTURE_VERTICAL_TAG):
            continue

        local_center = _local_point_for_structure(obj.matrix_world.translation, origin, structure_rotation)
        vertical_positions.append(local_center[axis_index])

    if len(vertical_positions) < 2:
        return None

    span_min = min(vertical_positions)
    span_max = max(vertical_positions)
    if span_max - span_min <= DIMENSION_DUPLICATE_TOLERANCE:
        return None

    return span_min, span_max


def _dimension_axis_for_segment(segment_objects, structure_rotation, dimensions):
    quote_axis = getattr(segment_objects, "quote_axis", None)
    if quote_axis in {"X", "Y", "Z"}:
        return quote_axis

    if any(_is_truss_object(obj) for obj in segment_objects):
        truss_axis = _truss_quote_axis(segment_objects, structure_rotation)
        if truss_axis is not None:
            return truss_axis

    layher_axes = [
        _layher_quote_axis(obj, structure_rotation)
        for obj in segment_objects
        if _is_layher_object(obj)
    ]
    horizontal_axes = [axis for axis in layher_axes if axis in {"X", "Y"}]
    if horizontal_axes:
        return max(
            ("X", "Y"),
            key=lambda axis: horizontal_axes.count(axis),
        )
    if any(axis == "Z" for axis in layher_axes):
        return "Z"

    return max(
        ("X", "Y", "Z"),
        key=lambda candidate_axis: dimensions[{"X": 0, "Y": 1, "Z": 2}[candidate_axis]],
    )


def _structure_dimension_color(structure_index):
    if structure_index < len(PDF_STRUCTURE_DIMENSION_COLORS):
        return PDF_STRUCTURE_DIMENSION_COLORS[structure_index]
    hue = (0.61 + structure_index * 0.61803398875) % 1.0
    return (*colorsys.hsv_to_rgb(hue, 0.85, 0.48), 1.0)


def _stage_perimeter_candidates(objects, rotation, color):
    decks = [obj for obj in objects if any(_has_tag(obj, tag) for tag in STAGE_DECK_THICKNESS_BY_TAG)]
    if not decks:
        return None
    origin = decks[0].matrix_world.translation
    inverse = rotation.inverted()
    levels = {}
    for obj in decks:
        points = [inverse @ (obj.matrix_world @ Vector(corner) - origin) for corner in obj.bound_box]
        low = Vector(tuple(min(p[i] for p in points) for i in range(3)))
        high = Vector(tuple(max(p[i] for p in points) for i in range(3)))
        # A deck rotated off the assembly's orthogonal grid needs polygon union,
        # not an axis-aligned bounding rectangle. Keep its existing dimensions.
        if any(min(abs(p[i] - low[i]), abs(p[i] - high[i])) > 0.0001
               for p in points for i in (0, 1)):
            return None
        levels.setdefault(round(high.z, 4), []).append((low.x, low.y, high.x, high.y))
    boundaries = [(z, DimensionLayout.rectangle_boundary(rectangles)) for z, rectangles in sorted(levels.items())]
    if len(boundaries) == 1 and len(boundaries[0][1]) == 4:
        return None
    candidates = []
    for z, edges in boundaries:
        for a, b in edges:
            edge = tuple(origin + rotation @ Vector((*point, z)) for point in (a, b))
            candidates.append({
                "color": color, "axis": "X" if a[1] == b[1] else "Y",
                "value": math.dist(a, b), "segment": tuple(objects),
                "world_edge": edge, "is_perimeter": True,
                "outward": rotation @ Vector((b[1] - a[1], a[0] - b[0], 0.0)),
                "span": None, "is_overall": False, "is_joint": False,
            })
    return candidates


def _build_dimension_candidates(structure_segments, structure_rotation, color=PDF_DIMENSION_COLOR):
    candidates = []
    seen = set()

    perimeter_objects = set()
    for segment_objects in structure_segments:
        if not segment_objects:
            continue

        if getattr(segment_objects, "quote_axis", None) in {"X", "Y"}:
            key = _segment_key(segment_objects)
            if key in perimeter_objects:
                continue
            perimeter = _stage_perimeter_candidates(segment_objects, structure_rotation, color)
            if perimeter is not None:
                perimeter_objects.add(key)
                for candidate in perimeter:
                    candidate["index"] = len(candidates)
                    candidates.append(candidate)
                continue

        local_box = _segment_local_box(segment_objects, structure_rotation)
        dimensions = local_box["dimensions"]
        axis = _dimension_axis_for_segment(segment_objects, structure_rotation, dimensions)
        axis_index = {"X": 0, "Y": 1, "Z": 2}[axis]
        span_override = _layher_center_span(segment_objects, axis, structure_rotation, local_box["origin"])
        value = (span_override[1] - span_override[0]) if span_override is not None else dimensions[axis_index]
        quote_end_offset = max(0.0, float(getattr(segment_objects, "quote_end_offset", 0.0)))
        is_individual_truss = bool(getattr(segment_objects, "is_individual_truss", False))
        if is_individual_truss:
            obj = segment_objects[0]
            value = _object_local_z_length(obj) * (obj.matrix_world.to_3x3() @ Vector((0, 0, 1))).length
        if quote_end_offset > 0.0:
            if span_override is None:
                span_override = (
                    local_box["min_corner"][axis_index],
                    local_box["max_corner"][axis_index] + quote_end_offset,
                )
            else:
                span_override = (span_override[0], span_override[1] + quote_end_offset)
            value += quote_end_offset
        if value <= DIMENSION_DUPLICATE_TOLERANCE:
            continue

        key = (_segment_key(segment_objects), axis)
        if key in seen:
            continue

        seen.add(key)
        candidates.append({
            "color": color,
            "axis": axis,
            "value": value,
            "segment": tuple(segment_objects),
            "index": len(candidates),
            "span": span_override,
            "is_overall": bool(getattr(segment_objects, "is_overall", False)),
            "is_joint": len(segment_objects) == 1 and _is_truss_joint_object(segment_objects[0]),
            "anchor_to_legs": axis == "Z" and quote_end_offset > 0.0,
            "is_individual_truss": is_individual_truss,
            "dimension_chain": getattr(segment_objects, "dimension_chain", None),
        })

    return candidates


@Connections.database_transaction()
def _build_general_dimension_candidates(objects, individual_truss_dimensions=False):
    candidates = []
    structure_objects = [obj for obj in objects if _is_structure_object(obj)]
    for group_index, group in enumerate(_connected_structure_groups(structure_objects)):
        rotation = _structure_rotation(group)
        group_min, group_max = _world_box(group)
        group_center = (group_min + group_max) * 0.5
        segments = (_build_structure_segments(group, individual_truss_dimensions=True)
                    if individual_truss_dimensions else _build_structure_segments(group))
        for candidate in _build_dimension_candidates(
            segments, rotation, color=_structure_dimension_color(group_index),
        ):
            candidate.update({
                "index": len(candidates),
                "structure_index": group_index,
                "structure_rotation": rotation,
                "structure_center": group_center,
            })
            candidates.append(candidate)
    return candidates


def _project_dimension_candidate(dimension_candidate, camera_rotation, center, structure_rotation, assembly_projected_center):
    axis = dimension_candidate["axis"]
    if dimension_candidate.get("is_individual_truss"):
        # Measure the actual member's local Z, even for an inclined module.
        axis = "Z"
        structure_rotation = dimension_candidate["segment"][0].matrix_world.to_quaternion().to_matrix()
    if dimension_candidate.get("is_perimeter"):
        a, b = dimension_candidate["world_edge"]
        p1, p2 = (_camera_point(camera_rotation, center, point) for point in (a, b))
        p1.z = p2.z = 0.0
        if (p2 - p1).length <= DIMENSION_DUPLICATE_TOLERANCE:
            return None
        world_axis = (b - a).normalized()
        return {
            "p1": p1, "p2": p2, "edge_options": [(p1, p2)],
            "value": dimension_candidate["value"], "candidate": dimension_candidate,
            "world_axis": world_axis, "world_span": (a.dot(world_axis), b.dot(world_axis)),
            "outward": camera_rotation.inverted() @ dimension_candidate["outward"],
        }
    local_box = _segment_local_box(dimension_candidate["segment"], structure_rotation)
    axis_index = {"X": 0, "Y": 1, "Z": 2}[axis]
    local_min = local_box["min_corner"]
    local_max = local_box["max_corner"]
    local_mid = (local_min + local_max) * 0.5
    span = dimension_candidate.get("span")
    axis_min = span[0] if span is not None else local_min[axis_index]
    axis_max = span[1] if span is not None else local_max[axis_index]
    other_axis_indices = [index for index in range(3) if index != axis_index]
    projected_center = camera_rotation.inverted() @ center
    candidates = []

    def local_world_point(local_point):
        return local_box["origin"] + (local_box["rotation"] @ local_point)

    anchor_boxes = [(local_min, local_max)]
    if dimension_candidate.get("anchor_to_legs"):
        inverse_rotation = structure_rotation.inverted()
        anchor_boxes = []
        for obj in dimension_candidate["segment"]:
            points = [inverse_rotation @ (obj.matrix_world @ Vector(corner) - local_box["origin"])
                      for corner in obj.bound_box]
            anchor_boxes.append((
                Vector(tuple(min(p[i] for p in points) for i in range(3))),
                Vector(tuple(max(p[i] for p in points) for i in range(3))),
            ))
    anchor_positions = sorted({
        (first_side, second_side)
        for low, high in anchor_boxes
        for first_side in (low[other_axis_indices[0]], high[other_axis_indices[0]])
        for second_side in (low[other_axis_indices[1]], high[other_axis_indices[1]])
    })
    for first_side, second_side in anchor_positions:
        p1_local = local_mid.copy()
        p2_local = local_mid.copy()
        p1_local[axis_index] = axis_min
        p2_local[axis_index] = axis_max
        p1_local[other_axis_indices[0]] = first_side
        p2_local[other_axis_indices[0]] = first_side
        p1_local[other_axis_indices[1]] = second_side
        p2_local[other_axis_indices[1]] = second_side

        p1_projected = camera_rotation.inverted() @ local_world_point(p1_local)
        p2_projected = camera_rotation.inverted() @ local_world_point(p2_local)
        p1_camera = Vector((p1_projected.x, p1_projected.y, 0.0))
        p2_camera = Vector((p2_projected.x, p2_projected.y, 0.0))
        if (p2_camera - p1_camera).length <= DIMENSION_DUPLICATE_TOLERANCE:
            continue

        direction_x, direction_y = _normalize_2d(p2_camera.x - p1_camera.x, p2_camera.y - p1_camera.y)
        normal = Vector((-direction_y, direction_x, 0.0))
        mid_camera = (p1_camera + p2_camera) * 0.5
        outside_score = abs((mid_camera - assembly_projected_center).dot(normal))
        candidates.append((outside_score, p1_camera, p2_camera))

    if not candidates:
        return None

    p1_camera, p2_camera = max(candidates, key=lambda candidate: candidate[0])[1:]
    if dimension_candidate.get("anchor_to_legs"):
        # Only the two outermost real supports can win the parallel lane search.
        direction = (p2_camera - p1_camera).normalized()
        normal = Vector((-direction.y, direction.x, 0.0))
        candidates = [select(candidates, key=lambda c: ((c[1] + c[2]) * 0.5).dot(normal))
                      for select in (min, max)]
    world_axis = (structure_rotation @ _dimension_axis_vector(axis)).normalized()
    span_start, span_end = local_mid.copy(), local_mid.copy()
    span_start[axis_index], span_end[axis_index] = axis_min, axis_max
    return {
        "p1": p1_camera - projected_center,
        "p2": p2_camera - projected_center,
        "edge_options": [(a - projected_center, b - projected_center) for _score, a, b in candidates],
        "value": dimension_candidate["value"],
        "candidate": dimension_candidate,
        "world_axis": world_axis,
        "world_span": (local_world_point(span_start).dot(world_axis),
                       local_world_point(span_end).dot(world_axis)),
        "centerline": tuple(_camera_point(camera_rotation, center, local_world_point(point))
                            for point in (span_start, span_end)),
    }


def _segment_orientation(point_a, point_b, point_c):
    return ((point_b.x - point_a.x) * (point_c.y - point_a.y)) - ((point_b.y - point_a.y) * (point_c.x - point_a.x))


def _projected_point_line_distance(point, segment_start, segment_end):
    line_length = math.hypot(segment_end.x - segment_start.x, segment_end.y - segment_start.y)
    if line_length <= 0.0001:
        return math.hypot(point.x - segment_start.x, point.y - segment_start.y)

    return abs(_segment_orientation(segment_start, segment_end, point)) / line_length


def _projected_dimension_midpoint(projected_dimension):
    return (projected_dimension["p1"] + projected_dimension["p2"]) * 0.5


def _projected_dimension_direction(projected_dimension):
    direction_x, direction_y = _normalize_2d(
        projected_dimension["p2"].x - projected_dimension["p1"].x,
        projected_dimension["p2"].y - projected_dimension["p1"].y,
    )
    if direction_x < -0.0001 or (abs(direction_x) <= 0.0001 and direction_y < 0.0):
        direction_x = -direction_x
        direction_y = -direction_y

    return direction_x, direction_y


def _projected_dimensions_are_parallel(first_dimension, second_dimension, tolerance):
    first_direction_x, first_direction_y = _projected_dimension_direction(first_dimension)
    second_direction_x, second_direction_y = _projected_dimension_direction(second_dimension)
    cross = (first_direction_x * second_direction_y) - (first_direction_y * second_direction_x)
    return abs(cross) <= tolerance


def _projected_dimensions_share_axis_midpoint(first_dimension, second_dimension, tolerance):
    if not _projected_dimensions_are_parallel(first_dimension, second_dimension, 0.05):
        return False

    direction_x, direction_y = _projected_dimension_direction(first_dimension)
    first_midpoint = _projected_dimension_midpoint(first_dimension)
    second_midpoint = _projected_dimension_midpoint(second_dimension)
    first_axis_midpoint = (first_midpoint.x * direction_x) + (first_midpoint.y * direction_y)
    second_axis_midpoint = (second_midpoint.x * direction_x) + (second_midpoint.y * direction_y)
    return abs(first_axis_midpoint - second_axis_midpoint) <= tolerance


def _projected_dimension_preference_key(projected_dimension):
    direction_x, direction_y = _projected_dimension_direction(projected_dimension)
    midpoint = _projected_dimension_midpoint(projected_dimension)
    if abs(direction_x) >= abs(direction_y):
        return midpoint.y, midpoint.x

    return midpoint.x, midpoint.y


def _projected_dimensions_are_redundant(first_dimension, second_dimension, tolerance, view_name=None):
    first_candidate = first_dimension["candidate"]
    second_candidate = second_dimension["candidate"]
    if abs(first_dimension["value"] - second_dimension["value"]) > tolerance:
        return False
    # Distinct front/back members can carry the same information in this view.
    # Entity identity must not prevent eliminating those projected duplicates.
    if _same_projected_dimension(first_dimension, second_dimension, tolerance):
        return True
    if first_candidate.get("is_perimeter") or second_candidate.get("is_perimeter"):
        return False
    if first_candidate.get("is_joint") or second_candidate.get("is_joint"):
        if _segment_key(first_candidate["segment"]) != _segment_key(second_candidate["segment"]):
            return False
    if view_name == "Iso":
        # Depth changes screen-space midpoints, not the measured stations in 3D.
        alignment = first_dimension["world_axis"].dot(second_dimension["world_axis"])
        if abs(alignment) >= 1.0 - 1e-6:
            first_span = sorted(first_dimension["world_span"])
            second_span = sorted(value * (1 if alignment >= 0 else -1)
                                 for value in second_dimension["world_span"])
            if all(abs(a - b) <= tolerance for a, b in zip(first_span, second_span)):
                return True
    if view_name != "Iso" and _projected_dimensions_share_axis_midpoint(first_dimension, second_dimension, tolerance):
        return True

    p1 = first_dimension["p1"]
    p2 = first_dimension["p2"]
    q1 = second_dimension["p1"]
    q2 = second_dimension["p2"]
    if not (
        _projected_point_line_distance(q1, p1, p2) <= tolerance
        and _projected_point_line_distance(q2, p1, p2) <= tolerance
        and _projected_point_line_distance(p1, q1, q2) <= tolerance
        and _projected_point_line_distance(p2, q1, q2) <= tolerance
    ):
        return False

    first_midpoint = _projected_dimension_midpoint(first_dimension)
    second_midpoint = _projected_dimension_midpoint(second_dimension)
    return _same_projected_point(first_midpoint, second_midpoint, tolerance)


def _remove_aligned_duplicate_dimensions(projected_dimensions, view_name=None):
    kept = []
    parents = {}

    def chain_root(key):
        parents.setdefault(key, key)
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    for projected_dimension in sorted(
        projected_dimensions,
        key=lambda dimension: (
            -dimension["value"],
            _projected_dimension_preference_key(dimension),
            dimension["candidate"]["index"],
        ),
    ):
        duplicate = next((other for other in kept if _projected_dimensions_are_redundant(
            projected_dimension, other, DIMENSION_DUPLICATE_TOLERANCE, view_name=view_name,
        )), None)
        if duplicate is not None:
            first = projected_dimension["candidate"].get("dimension_chain")
            second = duplicate["candidate"].get("dimension_chain")
            if first is not None and second is not None and view_name != "Iso":
                parents[chain_root(first)] = chain_root(second)
                # Keep anchors on both equivalent runs: the shared side must
                # not force a leader through the model to the hidden copy.
                duplicate["edge_options"] = duplicate.get("edge_options", [(duplicate["p1"], duplicate["p2"])]) + projected_dimension.get(
                    "edge_options", [(projected_dimension["p1"], projected_dimension["p2"])],
                )
            continue

        kept.append(projected_dimension)

    for dimension in kept:
        key = dimension["candidate"].get("dimension_chain")
        if key is not None:
            dimension["dimension_chain"] = chain_root(key)
    return sorted(kept, key=lambda dimension: dimension["candidate"]["index"])


def _view_dimension_data(
    scene,
    camera,
    center,
    dimension_candidates,
    view_name,
    structure_rotation,
    allowed_dimension_candidate_indices=None,
    drawing_objects=None,
):
    if not dimension_candidates:
        return None

    camera_rotation = camera.rotation_euler.to_matrix()
    frame_height = camera.data.ortho_scale
    frame_width = frame_height * (scene.render.resolution_x / max(scene.render.resolution_y, 1))
    overlay_depth = (camera.location - center).length * 0.5
    all_min_corner, all_max_corner = _world_box([obj for candidate in dimension_candidates for obj in candidate["segment"]])
    assembly_projected_center = camera_rotation.inverted() @ ((all_min_corner + all_max_corner) * 0.5)
    axes = []
    for dimension_candidate in dimension_candidates:
        if (
            allowed_dimension_candidate_indices is not None
            and dimension_candidate["index"] not in allowed_dimension_candidate_indices
        ):
            continue
        candidate_rotation = dimension_candidate.get("structure_rotation", structure_rotation)
        world_axis = candidate_rotation @ _dimension_axis_vector(dimension_candidate["axis"])
        if dimension_candidate.get("is_individual_truss"):
            world_axis = _object_local_z_world_axis(dimension_candidate["segment"][0])
        projected_axis = camera_rotation.inverted() @ world_axis
        if projected_axis.length_squared <= 0.000001 or abs(projected_axis.normalized().z) >= 0.97:
            continue

        candidate_center = dimension_candidate.get("structure_center")
        projected_structure_center = (
            camera_rotation.inverted() @ candidate_center
            if candidate_center is not None
            else assembly_projected_center
        )
        projected_dimension = _project_dimension_candidate(
            dimension_candidate,
            camera_rotation,
            center,
            candidate_rotation,
            projected_structure_center,
        )
        if projected_dimension is not None:
            projected_dimension["center"] = projected_structure_center - (camera_rotation.inverted() @ center)
            axes.append(projected_dimension)

    # Only deduplicate within each structure, as on its individual drawing page.
    axes_by_structure = {}
    for axis in axes:
        axes_by_structure.setdefault(axis["candidate"].get("structure_index"), []).append(axis)
    axes = [
        axis
        for structure_axes in axes_by_structure.values()
        for axis in _remove_aligned_duplicate_dimensions(structure_axes, view_name=view_name)
    ]

    structure_points = {}
    covered_uids = set()
    for candidate in dimension_candidates:
        group = candidate.get("structure_index", 0)
        points = structure_points.setdefault(group, [])
        for obj in candidate["segment"]:
            uid = _object_uid(obj)
            if uid in covered_uids:
                continue
            covered_uids.add(uid)
            points.extend(_camera_point(camera_rotation, center, obj.matrix_world @ Vector(corner))
                          for corner in obj.bound_box)
    perimeters = {group: DimensionLayout.convex_hull(points) for group, points in structure_points.items()}
    perimeter_groups = {c.get("structure_index", 0) for c in dimension_candidates if c.get("is_perimeter")}
    obstacles = [polygon for group, polygon in perimeters.items() if group not in perimeter_groups]
    perimeter_objects = {}
    for candidate in dimension_candidates:
        if candidate.get("structure_index", 0) in perimeter_groups:
            for obj in candidate["segment"]:
                perimeter_objects[_object_uid(obj)] = obj
    obstacles.extend(DimensionLayout.convex_hull([
        _camera_point(camera_rotation, center, obj.matrix_world @ Vector(corner))
        for corner in obj.bound_box
    ]) for obj in perimeter_objects.values())
    for obj in drawing_objects or ():
        if _object_uid(obj) not in covered_uids:
            obstacles.append(DimensionLayout.convex_hull([
                _camera_point(camera_rotation, center, obj.matrix_world @ Vector(corner))
                for corner in obj.bound_box
            ]))

    return {
        "view_name": view_name,
        "perimeters": perimeters,
        "obstacles": obstacles,
        "frame_width": frame_width,
        "frame_height": frame_height,
        "overlay_depth": overlay_depth,
        "axes": axes,
        "center": _camera_point(camera_rotation, center, (all_min_corner + all_max_corner) * 0.5),
    }


def _capture_attributes(owner, attribute_names):
    if owner is None:
        return {}

    values = {}
    for attribute_name in attribute_names:
        if hasattr(owner, attribute_name):
            value = getattr(owner, attribute_name)
            if hasattr(value, "__len__") and not isinstance(value, str):
                value = tuple(value)
            values[attribute_name] = value
    return values


def _restore_attributes(owner, values):
    if owner is None:
        return

    for attribute_name, value in values.items():
        try:
            setattr(owner, attribute_name, value)
        except (AttributeError, TypeError):
            pass


def _set_attribute_if_available(owner, attribute_name, value):
    if owner is None or not hasattr(owner, attribute_name):
        return

    try:
        setattr(owner, attribute_name, value)
    except (AttributeError, TypeError):
        pass


def _set_render_engine(scene):
    for engine in PDF_RENDER_ENGINE_CANDIDATES:
        try:
            scene.render.engine = engine
            return
        except TypeError:
            continue


def _configure_line_render(scene, view_layer):
    shading = getattr(scene.display, "shading", None)
    _set_attribute_if_available(shading, "type", 'SOLID')
    _set_attribute_if_available(shading, "color_type", 'MATERIAL')
    _set_attribute_if_available(shading, "background_type", 'VIEWPORT')
    _set_attribute_if_available(shading, "background_color", WHITE)
    _set_attribute_if_available(shading, "light", 'FLAT')
    _set_attribute_if_available(shading, "show_xray", True)
    _set_attribute_if_available(shading, "xray_alpha", 1.0)
    _set_attribute_if_available(shading, "show_wireframes", True)
    _set_attribute_if_available(shading, "wireframe_opacity", 1.0)
    _set_attribute_if_available(shading, "show_object_outline", True)
    _set_attribute_if_available(shading, "object_outline_color", PDF_LINE_COLOR)

    world = scene.world
    if world is not None:
        world.color = WHITE

    scene.render.use_freestyle = PDF_USE_FREESTYLE
    scene.render.film_transparent = True
    scene.render.image_settings.color_mode = 'RGBA'
    if hasattr(scene, "eevee"):
        scene.eevee.taa_render_samples = PDF_FALLBACK_EEVEE_TAA_RENDER_SAMPLES

    freestyle_settings = view_layer.freestyle_settings
    if not freestyle_settings.linesets:
        bpy.ops.scene.freestyle_lineset_add()

    for line_set in freestyle_settings.linesets:
        line_set.select_silhouette = True
        line_set.select_border = True
        line_set.select_crease = False
        line_set.select_edge_mark = False
        line_set.select_material_boundary = False
        line_set.select_contour = False
        line_set.visibility = 'VISIBLE'
        line_set.linestyle.color = PDF_LINE_COLOR
        line_set.linestyle.thickness = 1.2

    try:
        scene.view_settings.view_transform = 'Standard'
        scene.view_settings.look = 'None'
        scene.view_settings.exposure = 0.0
        scene.view_settings.gamma = 1.0
    except TypeError:
        pass


def _capture_freestyle_settings(scene, view_layer):
    freestyle_settings = view_layer.freestyle_settings
    line_sets = []

    for line_set in freestyle_settings.linesets:
        line_sets.append({
            "line_set": line_set,
            "values": _capture_attributes(
                line_set,
                (
                    "select_silhouette",
                    "select_border",
                    "select_crease",
                    "select_edge_mark",
                    "select_material_boundary",
                    "select_contour",
                    "visibility",
                ),
            ),
            "linestyle": _capture_attributes(line_set.linestyle, ("color", "thickness")),
        })

    return {
        "use_freestyle": scene.render.use_freestyle,
        "line_set_count": len(freestyle_settings.linesets),
        "line_sets": line_sets,
    }


def _restore_freestyle_settings(scene, view_layer, state):
    scene.render.use_freestyle = state["use_freestyle"]
    freestyle_settings = view_layer.freestyle_settings

    while len(freestyle_settings.linesets) > state["line_set_count"]:
        freestyle_settings.linesets.remove(freestyle_settings.linesets[-1])

    for line_set_state in state["line_sets"]:
        line_set = line_set_state["line_set"]
        try:
            _restore_attributes(line_set, line_set_state["values"])
            _restore_attributes(line_set.linestyle, line_set_state["linestyle"])
        except ReferenceError:
            pass


def _create_surface_material(color=None):
    name = "Stagehand PDF White Surface" if color is None else "Stagehand PDF Truss"
    color = color or OPAQUE_WHITE
    material = bpy.data.materials.new(name)
    material.diffuse_color = color
    material.use_nodes = True

    nodes = material.node_tree.nodes
    nodes.clear()

    output_node = nodes.new(type="ShaderNodeOutputMaterial")
    emission_node = nodes.new(type="ShaderNodeEmission")
    emission_node.inputs["Color"].default_value = color
    emission_node.inputs["Strength"].default_value = 1.0
    material.node_tree.links.new(emission_node.outputs["Emission"], output_node.inputs["Surface"])

    return material


def _create_dimension_material(color=PDF_DIMENSION_COLOR):
    material = bpy.data.materials.new("Stagehand PDF Dimension")
    material.diffuse_color = color
    material.use_nodes = True

    nodes = material.node_tree.nodes
    nodes.clear()

    output_node = nodes.new(type="ShaderNodeOutputMaterial")
    emission_node = nodes.new(type="ShaderNodeEmission")
    emission_node.inputs["Color"].default_value = color
    emission_node.inputs["Strength"].default_value = 1.0
    material.node_tree.links.new(emission_node.outputs["Emission"], output_node.inputs["Surface"])

    return material


def _create_line_render_objects(scene, objects, hidden_objects=None, object_materials=None):
    surface_material = _create_surface_material()
    object_materials = object_materials or {}
    temporary_objects = []
    original_hide_render = []
    hidden_objects = hidden_objects or objects

    for obj in hidden_objects:
        original_hide_render.append((obj, obj.hide_render))
        obj.hide_render = True

    for obj in objects:
        line_obj = obj.copy()
        # Render copies must not participate in UID repair or catalogue mesh sharing.
        stagehand = getattr(line_obj, "stagehand", None)
        if stagehand is not None:
            stagehand.is_stagehand_object = False
            stagehand.uid = ""
        line_obj.data = obj.data.copy()
        line_obj.animation_data_clear()
        line_obj.name = f"Stagehand PDF Line {obj.name}"
        line_obj.parent = None
        line_obj.matrix_world = obj.matrix_world.copy()
        line_obj.data.materials.clear()
        line_obj.data.materials.append(object_materials.get(obj, surface_material))
        line_obj.hide_render = False

        scene.collection.objects.link(line_obj)
        temporary_objects.append(line_obj)

    return temporary_objects, surface_material, original_hide_render


def _remove_temporary_render_objects(temporary_objects, materials):
    objects = set(temporary_objects)
    data_blocks = {obj.data for obj in objects if obj.data is not None}
    if objects:
        bpy.data.batch_remove(ids=objects)

    # Check users after unlinking objects so shared or retained data survives.
    unused_data = {data for data in data_blocks if data.users == 0}
    if unused_data:
        bpy.data.batch_remove(ids=unused_data)

    unused_materials = {material for material in materials if material.users == 0}
    if unused_materials:
        bpy.data.batch_remove(ids=unused_materials)


def _remove_line_render_objects(temporary_objects, surface_material, original_hide_render):
    for obj, hide_render in original_hide_render:
        try:
            obj.hide_render = hide_render
        except ReferenceError:
            pass

    _remove_temporary_render_objects(
        temporary_objects, (surface_material,) if surface_material is not None else (),
    )


def _camera_overlay_point(camera_rotation, center, point, overlay_depth=0.0):
    return center + (camera_rotation @ Vector((point.x, point.y, overlay_depth)))


def _add_dimension_curve(scene, name, points, material, bevel_depth):
    curve = bpy.data.curves.new(name, 'CURVE')
    curve.dimensions = '3D'
    curve.resolution_u = 1
    curve.bevel_depth = bevel_depth
    curve.bevel_resolution = 0

    for start, end in points:
        spline = curve.splines.new('POLY')
        spline.points.add(1)
        spline.points[0].co = (start.x, start.y, start.z, 1.0)
        spline.points[1].co = (end.x, end.y, end.z, 1.0)

    curve.materials.append(material)
    obj = bpy.data.objects.new(name, curve)
    scene.collection.objects.link(obj)
    return obj


def _add_dimension_text(scene, name, text, location, camera, material, size, direction_x, direction_y):
    curve = bpy.data.curves.new(name, 'FONT')
    curve.body = text
    curve.align_x = 'CENTER'
    curve.align_y = 'CENTER'
    curve.size = size
    curve.materials.append(material)

    obj = bpy.data.objects.new(name, curve)
    obj.location = location
    obj.rotation_euler = camera.rotation_euler
    if direction_x < 0.0:
        direction_x = -direction_x
        direction_y = -direction_y
    obj.rotation_euler.rotate_axis('Z', math.atan2(direction_y, direction_x))
    scene.collection.objects.link(obj)
    return obj


def _place_view_dimensions(dimension_data, scale):
    text_size = scale * 0.018
    features = []
    for axis in dimension_data["axes"]:
        if axis["value"] <= 0.01:
            continue
        label = _format_dimension(axis["value"])
        group = axis["candidate"].get("structure_index", 0)
        chain = axis.get("dimension_chain")
        direction = _projected_dimension_direction(axis)
        features.append({
            "shortest_exit": dimension_data.get("view_name") == "Iso",
            "axis": axis,
            "group": group,
            "chain": (group, chain, tuple(round(v, 4) for v in direction)) if chain is not None else None,
            "outward": tuple(axis["outward"])[:2] if "outward" in axis else None,
            "center": tuple(axis.get("center", dimension_data["center"]))[:2],
            "perimeter": ([tuple(axis["p1"])[:2], tuple(axis["p2"])[:2]]
                          if axis["candidate"].get("is_perimeter")
                          else dimension_data["perimeters"][group]),
            "edges": [(tuple(a)[:2], tuple(b)[:2])
                      for a, b in axis.get("edge_options", [(axis["p1"], axis["p2"])])],
            "text_width": len(label) * text_size * 0.64,
        })
    return DimensionLayout.place_dimensions(
        features, dimension_data["obstacles"], text_size,
    )


def _create_dimension_render_objects(scene, camera, center, dimension_data):
    if dimension_data is None:
        return [], None
    camera_rotation = camera.rotation_euler.to_matrix()
    materials_by_color = {}
    temporary_objects = []
    scale = dimension_data.get("layout_scale", camera.data.ortho_scale)
    text_size = scale * 0.018
    bevel_depth = scale * 0.00065
    overlay_depth = dimension_data["overlay_depth"]
    placements, conflicts = _place_view_dimensions(dimension_data, scale)
    dimension_data["layout_conflicts"] = conflicts
    dimension_data["placements"] = placements

    def world_point(point):
        return _camera_overlay_point(
            camera_rotation, center, Vector((point[0], point[1], 0.0)), overlay_depth,
        )

    for index, placement in enumerate(placements):
        axis = placement["feature"]["axis"]
        color = tuple(axis["candidate"].get("color", PDF_DIMENSION_COLOR))
        if color not in materials_by_color:
            materials_by_color[color] = _create_dimension_material(color)
        material = materials_by_color[color]
        world_segments = [
            (world_point(a), world_point(b))
            for a, b in placement["main"] + placement["extensions"]
        ]
        temporary_objects.append(_add_dimension_curve(
            scene, f"Stagehand PDF Dimension Lines {index}",
            world_segments, material, bevel_depth,
        ))
        temporary_objects.append(_add_dimension_text(
            scene, f"Stagehand PDF Dimension Text {index}",
            _format_dimension(axis["value"]), world_point(placement["label"]),
            camera, material, text_size, *placement["direction"],
        ))
    return temporary_objects, tuple(materials_by_color.values())


def _remove_dimension_render_objects(temporary_objects, materials):
    _remove_temporary_render_objects(temporary_objects, materials or ())


def _render_view(
    context,
    view_name,
    center,
    objects,
    dimension_candidates,
    structure_rotation,
    temp_directory,
    profiler=None,
    conversion_executor=None,
    profile_label=None,
    allowed_dimension_candidate_indices=None,
    visible_dimension_candidate_indices=None,
    color_mode=False,
):
    view_started_at = time.perf_counter()
    scene = context.scene
    camera_data = bpy.data.cameras.new(f"Stagehand PDF {view_name} Camera Data")
    camera = bpy.data.objects.new(f"Stagehand PDF {view_name} Camera", camera_data)
    scene.collection.objects.link(camera)

    setup_started_at = time.perf_counter()
    view_direction, view_up = _view_direction_and_up(view_name, structure_rotation)
    view_center = center.copy()
    _set_camera_view(scene, camera, view_center, objects, view_direction, view_up)
    if not color_mode:
        _expand_camera_for_dimensions(scene, camera)
    layout_scale = camera.data.ortho_scale
    if profiler is not None:
        profiler.record_since("view setup", setup_started_at)

    dimension_objects = []
    dimension_material = None

    output_path = Path(temp_directory) / f"{view_name.lower()}.png"
    try:
        fitting_started_at = time.perf_counter()
        dimension_data = _view_dimension_data(
            scene, camera, view_center, dimension_candidates, view_name, structure_rotation,
            allowed_dimension_candidate_indices=allowed_dimension_candidate_indices,
            drawing_objects=objects,
        )
        if dimension_data is not None:
            dimension_data["layout_scale"] = layout_scale
        dimension_objects, dimension_material = _create_dimension_render_objects(scene, camera, view_center, dimension_data)
        context.view_layer.update()
        # An orthographic camera can be fitted to the finished world-space
        # annotations without solving their layout again after each pan/zoom.
        _fit_camera_to_projected_objects(scene, camera, list(objects) + dimension_objects, view_center)
        if visible_dimension_candidate_indices is not None and dimension_data is not None:
            visible_dimension_candidate_indices.update(
                axis_dimension["candidate"]["index"]
                for axis_dimension in dimension_data["axes"]
            )
        if profiler is not None:
            profiler.record_since("dimension fitting", fitting_started_at)
            profiler.count("fit passes", 1)
            profiler.count("dimension objects", len(dimension_objects))
        if dimension_data is not None and dimension_data.get("layout_conflicts", 0):
            print(f"Stagehand PDF: review dimension layout in {profile_label or view_name}; "
                  f"{dimension_data['layout_conflicts']} remaining conflicts")
            if profiler is not None:
                profiler.count("views with dimension conflicts")

        scene.camera = camera
        scene.render.filepath = str(output_path)
        render_started_at = time.perf_counter()
        bpy.ops.render.render(write_still=True)
        if profiler is not None:
            render_duration = time.perf_counter() - render_started_at
            profiler.record("render", render_duration)
            profiler.record_view(profile_label or view_name, render_duration)

        image_load_started_at = time.perf_counter()
        image = bpy.data.images.load(str(output_path))
        if profiler is not None:
            profiler.record_since("image load", image_load_started_at)
        try:
            pixel_read_started_at = time.perf_counter()
            image_size = tuple(image.size)
            pixels = list(image.pixels)
            outline_ink_gain = (
                PDF_WORKBENCH_OUTLINE_INK_GAIN
                if scene.render.engine == 'BLENDER_WORKBENCH'
                else 1.0
            )
            if profiler is not None:
                profiler.record_since("pixel read", pixel_read_started_at)

            if conversion_executor is None:
                image_convert_started_at = time.perf_counter()
                converted_image = _image_pixels_to_pdf_rgb(image_size, pixels, outline_ink_gain)
                if profiler is not None:
                    profiler.record_since("image conversion", image_convert_started_at)
                return converted_image

            return conversion_executor.submit(_timed_image_pixels_to_pdf_rgb, image_size, pixels, outline_ink_gain)
        finally:
            bpy.data.images.remove(image)
    finally:
        dimension_cleanup_started_at = time.perf_counter()
        _remove_dimension_render_objects(dimension_objects, dimension_material)
        if profiler is not None:
            profiler.record_since("dimension cleanup", dimension_cleanup_started_at)

        camera_cleanup_started_at = time.perf_counter()
        bpy.data.objects.remove(camera, do_unlink=True)
        bpy.data.cameras.remove(camera_data)
        if profiler is not None:
            profiler.record_since("camera cleanup", camera_cleanup_started_at)
            profiler.record_since("view total", view_started_at)


def _image_to_pdf_rgb(image):
    return _image_pixels_to_pdf_rgb(tuple(image.size), list(image.pixels))


def _timed_image_pixels_to_pdf_rgb(image_size, pixels, outline_ink_gain=1.0):
    started_at = time.perf_counter()
    return _image_pixels_to_pdf_rgb(image_size, pixels, outline_ink_gain), time.perf_counter() - started_at


def _image_pixels_to_pdf_rgb(image_size, pixels, outline_ink_gain=1.0):
    if np is not None:
        return _image_pixels_to_pdf_rgb_numpy(image_size, pixels, outline_ink_gain)

    return _image_pixels_to_pdf_rgb_python(image_size, pixels, outline_ink_gain)


def _image_pixels_to_pdf_rgb_numpy(image_size, pixels, outline_ink_gain=1.0):
    width, height = image_size
    pixel_array = np.asarray(pixels, dtype=np.float32).reshape((height, width, 4))
    rgb_array = pixel_array[:, :, :3]
    alpha_array = pixel_array[:, :, 3:4]
    rgb_array = np.flipud((rgb_array * alpha_array) + (1.0 - alpha_array))
    if outline_ink_gain != 1.0:
        neutral_pixels = np.ptp(rgb_array, axis=2) <= PDF_NEUTRAL_COLOR_TOLERANCE
        rgb_array[neutral_pixels] = 1.0 - ((1.0 - rgb_array[neutral_pixels]) * outline_ink_gain)
    rgb_array = np.clip(rgb_array * 255.0, 0.0, 255.0).astype(np.uint8, copy=False)

    return {
        "width": width,
        "height": height,
        "data": rgb_array.tobytes(),
    }


def _image_pixels_to_pdf_rgb_python(image_size, pixels, outline_ink_gain=1.0):
    width, height = image_size
    data = bytearray(width * height * 3)
    target = 0

    for y in range(height - 1, -1, -1):
        row_start = y * width * 4
        for x in range(width):
            pixel_start = row_start + x * 4
            alpha = pixels[pixel_start + 3]
            red = pixels[pixel_start] * alpha + (1.0 - alpha)
            green = pixels[pixel_start + 1] * alpha + (1.0 - alpha)
            blue = pixels[pixel_start + 2] * alpha + (1.0 - alpha)
            if outline_ink_gain != 1.0 and max(red, green, blue) - min(red, green, blue) <= PDF_NEUTRAL_COLOR_TOLERANCE:
                red = 1.0 - ((1.0 - red) * outline_ink_gain)
                green = 1.0 - ((1.0 - green) * outline_ink_gain)
                blue = 1.0 - ((1.0 - blue) * outline_ink_gain)
            data[target] = max(0, min(255, int(red * 255.0)))
            data[target + 1] = max(0, min(255, int(green * 255.0)))
            data[target + 2] = max(0, min(255, int(blue * 255.0)))
            target += 3

    return {
        "width": width,
        "height": height,
        "data": bytes(data),
    }


def _resolve_pdf_image(image_or_future, profiler=None):
    if not isinstance(image_or_future, Future):
        return image_or_future

    wait_started_at = time.perf_counter()
    image, conversion_duration = image_or_future.result()
    if profiler is not None:
        profiler.record_since("image conversion wait", wait_started_at)
        profiler.record("image conversion worker", conversion_duration)
    return image


def _resolve_rendered_pages(rendered_pages, profiler=None):
    resolve_started_at = time.perf_counter()
    for rendered_views in rendered_pages:
        for view_name, image_or_future in rendered_views.items():
            rendered_views[view_name] = _resolve_pdf_image(image_or_future, profiler=profiler)

    if profiler is not None:
        profiler.record_since("image conversion resolve", resolve_started_at)


def _pdf_escape(value):
    return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _pdf_text_line(font_size, x, y, text):
    return f"BT /F1 {font_size} Tf {x:.2f} {y:.2f} Td ({_pdf_escape(text)}) Tj ET"


def _pdf_right_text_line(font_size, right_x, y, text):
    estimated_width = len(text) * font_size * 0.55
    return _pdf_text_line(font_size, right_x - estimated_width, y, text)


def _pdf_page_number_line(page_index, page_count):
    return _pdf_right_text_line(
        9,
        PAGE_WIDTH - PAGE_MARGIN,
        PAGE_MARGIN * 0.45,
        f"{page_index}/{page_count}",
    )


def _pdf_stream(data):
    if isinstance(data, str):
        data = data.encode("latin-1")
    return b"<< /Length " + str(len(data)).encode("ascii") + b" >>\nstream\n" + data + b"\nendstream"


def _pdf_image_stream(image):
    compressed = zlib.compress(image["data"])
    header = (
        f"<< /Type /XObject /Subtype /Image /Width {image['width']} "
        f"/Height {image['height']} /ColorSpace /DeviceRGB "
        f"/BitsPerComponent 8 /Filter /FlateDecode /Length {len(compressed)} >>\n"
    ).encode("ascii")
    return header + b"stream\n" + compressed + b"\nendstream"


def _bom_entry_data(obj):
    stagehand = getattr(obj, "stagehand", None)
    if stagehand is not None and getattr(stagehand, "is_stagehand_object", False):
        from . import LoadCatalogue

        raw_asset_id = int(getattr(stagehand, "asset_id", 0))
        asset_id = LoadCatalogue.canonical_asset_id(raw_asset_id)
        canonical_data = LoadCatalogue.canonical_asset_data(raw_asset_id) or {}
        item_name = (
            str(canonical_data.get("name", "")).strip()
            or str(stagehand.catalogueName).strip()
            or obj.name_full
        )
        if asset_id == 0:
            return {
                "key": ("stagehand-unassigned", item_name.casefold()),
                "name": item_name,
            }
        return {
            "key": ("stagehand", asset_id),
            "name": item_name,
        }

    return {
        "key": ("mesh", obj.name_full.casefold()),
        "name": obj.name_full,
    }


def _truss_color_map(objects):
    # Use the same article identity as the BOM, including catalogue variants.
    articles = {}
    keys = {}
    for obj in objects:
        if not _is_truss_object(obj) or _is_structure_joint_object(obj):
            continue
        entry = _bom_entry_data(obj)
        keys[obj] = entry["key"]
        articles[entry["key"]] = entry["name"]

    styles = {}
    for index, key in enumerate(sorted(articles, key=lambda k: (articles[k].casefold(), k))):
        if index < len(PDF_TRUSS_COLORS):
            color = PDF_TRUSS_COLORS[index]
        else:
            color = colorsys.hsv_to_rgb((index * 0.61803398875) % 1.0, 0.74, 0.78)
        styles[key] = (articles[key], color)
    return {obj: styles[key] for obj, key in keys.items()}


def _truss_legend(objects, color_map):
    return sorted({color_map[obj] for obj in objects if obj in color_map},
                  key=lambda item: (item[0].casefold(), item[1]))


def _collect_bom_entries(objects):
    grouped_entries = OrderedDict()

    for obj in objects:
        entry_data = _bom_entry_data(obj)
        entry = grouped_entries.get(entry_data["key"])
        if entry is None:
            entry = {
                "name": entry_data["name"],
                "quantity": 0,
            }
            grouped_entries[entry_data["key"]] = entry

        entry["quantity"] += 1

    return sorted(
        grouped_entries.values(),
        key=lambda entry: (entry["name"].casefold(), entry["quantity"]),
    )


def _object_truss_z_dimension(obj):
    box = _segment_local_box([obj], obj.matrix_world.to_quaternion().to_matrix())
    dimensions = box["dimensions"]
    return abs(dimensions.z)


def _is_truss_object_for_link_type(obj, link_type):
    if not _is_truss_object(obj) or _is_truss_joint_object(obj) or _is_special_truss_object(obj):
        return False

    for _index, link in Connections.iter_object_links(obj):
        if int(link.type) == int(link_type):
            return True

    return False


def _collect_truss_length_entries(objects, link_type):
    truss_objects = [obj for obj in objects if _is_truss_object_for_link_type(obj, link_type)]
    object_by_uid = {_object_uid(obj): obj for obj in truss_objects}
    unvisited_uids = set(object_by_uid)
    grouped_lengths = {}

    while unvisited_uids:
        start_uid = min(unvisited_uids)
        pending = [object_by_uid[start_uid]]
        component = []
        unvisited_uids.remove(start_uid)

        while pending:
            current_obj = pending.pop()
            component.append(current_obj)

            for _link_index, other_obj, _other_link_index, _other_link in Connections.iter_connected_links(current_obj):
                other_uid = _object_uid(other_obj)
                if other_uid not in unvisited_uids:
                    continue
                if not _is_truss_object_for_link_type(other_obj, link_type):
                    continue

                unvisited_uids.remove(other_uid)
                pending.append(other_obj)

        length_value = round(sum(_object_truss_z_dimension(obj) for obj in component), 4)
        entry = grouped_lengths.get(length_value)
        if entry is None:
            entry = {
                "length": length_value,
                "label": _format_dimension(length_value),
                "quantity": 0,
            }
            grouped_lengths[length_value] = entry

        entry["quantity"] += 1

    return [grouped_lengths[key] for key in sorted(grouped_lengths)]


def _active_link_indexes(obj):
    active_indexes = []

    for index, _link in Connections.iter_object_links(obj):
        other_obj, other_link, _other_link_index = Connections.get_connected_link(obj, index)
        if other_obj is not None and other_link is not None:
            active_indexes.append(index)

    return active_indexes


def _cube_category(active_indexes):
    active_set = set(active_indexes)
    active_count = len(active_set)
    opposite_pairs = ({0, 1}, {2, 3}, {4, 5})
    opposite_pair_count = sum(1 for pair in opposite_pairs if pair.issubset(active_set))

    if active_count == 0:
        return "senza vie"
    if active_count == 1:
        return "1 via"
    if active_count == 2:
        return "2 vie dritte" if opposite_pair_count == 1 else "2 vie ad angolo"
    if active_count == 3:
        return "3 vie a T" if opposite_pair_count >= 1 else "3 vie ad angolo"
    if active_count == 4:
        return "4 vie a croce" if opposite_pair_count >= 2 else "4 vie a T"
    if active_count == 5:
        return "5 vie"
    return "6 vie"


def _collect_cube_type_entries(objects, asset_id):
    from . import LoadCatalogue

    category_order = [
        "senza vie",
        "1 via",
        "2 vie dritte",
        "2 vie ad angolo",
        "3 vie a T",
        "3 vie ad angolo",
        "4 vie a croce",
        "4 vie a T",
        "5 vie",
        "6 vie",
    ]
    category_counts = OrderedDict((category, 0) for category in category_order)

    for obj in objects:
        stagehand = getattr(obj, "stagehand", None)
        if stagehand is None or not getattr(stagehand, "is_stagehand_object", False):
            continue
        object_asset_id = LoadCatalogue.canonical_asset_id(
            getattr(stagehand, "asset_id", 0)
        )
        if object_asset_id != asset_id:
            continue

        category_counts[_cube_category(_active_link_indexes(obj))] += 1

    return [
        {"label": category, "quantity": quantity}
        for category, quantity in category_counts.items()
        if quantity > 0
    ]


def _collect_fastener_totals(objects):
    connection_keys = set()
    total_ovetti_tratte = 0
    total_chiodi_coppiglie_tratte = 0
    total_chiodi_coppiglie_cubi = 0
    counted_link_types = {int(StagehandLinkType.LITEC30), int(StagehandLinkType.LITEC40)}

    for obj in objects:
        stagehand = getattr(obj, "stagehand", None)
        if stagehand is None or not getattr(stagehand, "is_stagehand_object", False):
            continue

        for index, link in Connections.iter_object_links(obj):
            if int(link.type) not in counted_link_types:
                continue

            other_obj, other_link, _other_link_index = Connections.get_connected_link(obj, index)
            if other_obj is None or other_link is None or int(other_link.type) not in counted_link_types:
                continue

            key = tuple(sorted((f"{_object_uid(obj)}:{index}", f"{_object_uid(other_obj)}:{_other_link_index}")))
            if key in connection_keys:
                continue

            connection_keys.add(key)
            if _is_truss_joint_object(obj) or _is_truss_joint_object(other_obj):
                total_chiodi_coppiglie_cubi += 4
            else:
                total_ovetti_tratte += 4
                total_chiodi_coppiglie_tratte += 8

    return {
        "ovetti_tratte": total_ovetti_tratte,
        "chiodi_coppiglie_tratte": total_chiodi_coppiglie_tratte,
        "chiodi_coppiglie_cubi_basi": total_chiodi_coppiglie_cubi,
    }


@Connections.database_transaction()
def _collect_structure_details(objects):
    return {
        "litec30_lengths": _collect_truss_length_entries(objects, StagehandLinkType.LITEC30),
        "litec40_lengths": _collect_truss_length_entries(objects, StagehandLinkType.LITEC40),
        "cube30_types": _collect_cube_type_entries(objects, 9),
        "cube40_types": _collect_cube_type_entries(objects, 34),
        "special_trusses": _collect_bom_entries([obj for obj in objects if _is_special_truss_object(obj)]),
        "fasteners": _collect_fastener_totals(objects),
    }


def _truncate_pdf_text(text, max_characters):
    if len(text) <= max_characters:
        return text
    return f"{text[:max(0, max_characters - 3)].rstrip()}..."


def _bom_page_content_stream(rows, page_title, show_title=True):
    top_y = PAGE_HEIGHT - PAGE_MARGIN
    row_height = 18.0
    header_rows = 1 if show_title else 0
    table_top = top_y - 42.0 if show_title else top_y
    table_width = PAGE_WIDTH - (PAGE_MARGIN * 2.0)
    item_column_x = PAGE_MARGIN + 12.0
    quantity_column_x = PAGE_WIDTH - PAGE_MARGIN - 54.0
    quantity_divider_x = PAGE_WIDTH - PAGE_MARGIN - 72.0
    table_bottom = table_top - (row_height * (len(rows) + header_rows))

    content = ["q"]
    if show_title:
        content.extend([
            _pdf_text_line(18, PAGE_MARGIN, top_y - 7.0, page_title),
            _pdf_text_line(14, PAGE_MARGIN, top_y - 29.0, "Elenco materiale"),
        ])

    content.append(f"{PAGE_MARGIN:.2f} {table_bottom:.2f} {table_width:.2f} {table_top - table_bottom:.2f} re S")

    separator_count = len(rows) + header_rows - 1
    for line_index in range(1, separator_count + 1):
        y = table_top - (row_height * line_index)
        content.append(
            f"{PAGE_MARGIN:.2f} {y:.2f} m {PAGE_WIDTH - PAGE_MARGIN:.2f} {y:.2f} l S"
        )

    content.append(f"{quantity_divider_x:.2f} {table_bottom:.2f} m {quantity_divider_x:.2f} {table_top:.2f} l S")
    if show_title:
        content.extend([
            _pdf_text_line(11, item_column_x, table_top - 12.0, "Item"),
            _pdf_text_line(11, quantity_column_x, table_top - 12.0, "Qty"),
        ])

    for row_index, row in enumerate(rows, start=1):
        baseline_y = table_top - (row_height * (row_index + header_rows - 1)) - 12.0
        content.extend([
            _pdf_text_line(10, item_column_x, baseline_y, _truncate_pdf_text(row["name"], 88)),
            _pdf_text_line(10, quantity_column_x, baseline_y, str(row["quantity"])),
        ])

    content.append("Q")
    return "\n".join(content)


def _bom_rows_per_page(show_title=True):
    top_y = PAGE_HEIGHT - PAGE_MARGIN
    row_height = 18.0
    table_top = top_y - 42.0 if show_title else top_y
    header_rows = 1 if show_title else 0
    available_height = table_top - PAGE_MARGIN
    return max(1, int(available_height // row_height) - header_rows)


def _bom_page_streams(title, bom_entries):
    if not bom_entries:
        bom_entries = [{"name": "No visible items", "quantity": 0}]

    page_streams = []
    start = 0
    page_index = 1

    while start < len(bom_entries):
        show_title = page_index == 1
        rows_per_page = _bom_rows_per_page(show_title=show_title)
        page_rows = bom_entries[start:start + rows_per_page]
        page_streams.append(_bom_page_content_stream(page_rows, title, show_title=show_title))
        start += rows_per_page
        page_index += 1

    return page_streams


def _detail_page_streams(details):
    top_y = PAGE_HEIGHT - PAGE_MARGIN
    left_x = PAGE_MARGIN
    bottom_y = PAGE_MARGIN
    line_height = 17.0
    page_streams = []
    content = None
    y = None

    def start_page(page_index):
        nonlocal content, y
        y = top_y - 7.0
        content = ["q"]
        if page_index == 1:
            content.append(_pdf_text_line(18, left_x, y, "Dettagli Strutture"))
            y -= line_height + 10.0

    def finish_page():
        content.append("Q")
        page_streams.append("\n".join(content))

    def add_line(text, font_size=10, extra_gap=0.0, before_gap=0.0):
        nonlocal y
        if y - before_gap < bottom_y:
            finish_page()
            start_page(len(page_streams) + 1)

        y -= before_gap
        if y < bottom_y:
            finish_page()
            start_page(len(page_streams) + 1)

        content.append(_pdf_text_line(font_size, left_x, y, text))
        y -= line_height + extra_gap

    def format_meters_label(length_value):
        centimeters = length_value * 100.0
        if centimeters >= 100.0:
            meters = centimeters / 100.0
            if abs(meters - round(meters)) <= 0.0001:
                return f"{int(round(meters))} metri"
            return f"{meters:.2f} metri"
        if abs(centimeters - round(centimeters)) <= 0.0001:
            return f"{int(round(centimeters))} cm"
        return f"{centimeters:.0f} cm"

    start_page(1)
    add_line("Lunghezze americane da 30", font_size=13, extra_gap=2.0)

    if details["litec30_lengths"]:
        for entry in details["litec30_lengths"]:
            add_line(f"- {entry['quantity']} da {format_meters_label(entry['length'])}")
    else:
        add_line("- Nessuna")

    add_line("Tipi di cubi da 30", font_size=13, extra_gap=2.0, before_gap=8.0)
    if details["cube30_types"]:
        for entry in details["cube30_types"]:
            add_line(f"- {entry['quantity']} da {entry['label']}")
    else:
        add_line("- Nessuna")

    add_line("Lunghezze americane da 40", font_size=13, extra_gap=2.0, before_gap=8.0)
    if details["litec40_lengths"]:
        for entry in details["litec40_lengths"]:
            add_line(f"- {entry['quantity']} da {format_meters_label(entry['length'])}")
    else:
        add_line("- Nessuna")

    add_line("Tipi di cubi da 40", font_size=13, extra_gap=2.0, before_gap=8.0)
    if details["cube40_types"]:
        for entry in details["cube40_types"]:
            add_line(f"- {entry['quantity']} da {entry['label']}")
    else:
        add_line("- Nessuna")

    if details.get("special_trusses"):
        add_line("Americane speciali", font_size=13, extra_gap=2.0, before_gap=8.0)
        for entry in details["special_trusses"]:
            add_line(f"- {entry['quantity']} x {_truncate_pdf_text(entry['name'], 100)}")

    add_line(f"{details['fasteners']['ovetti_tratte']} totale ovetti per le tratte", font_size=12, before_gap=8.0)
    add_line(
        f"{details['fasteners']['chiodi_coppiglie_tratte']} totale chiodi e coppiglie per le tratte",
        font_size=12,
    )
    add_line(
        f"{details['fasteners']['chiodi_coppiglie_cubi_basi']} totale chiodi e coppiglie per i cubi e le basi",
        font_size=12,
    )

    finish_page()
    return page_streams


def _format_dimension(value):
    centimeters = value * 100.0
    if centimeters >= 100.0:
        return f"{centimeters / 100.0:.2f} m"
    return f"{centimeters:.0f} cm"


def _normalize_2d(x, y):
    length = math.hypot(x, y)
    if length <= 0.0001:
        return 0.0, 1.0
    return x / length, y / length


def _dimension_layout_box(q1, q2, label_point, text_width, text_height, normal, direction):
    del q1, q2

    points = [label_point]
    tick_padding = max(text_height * 0.15, 0.01)
    along_padding = text_width * 0.5
    normal_padding = text_height * 0.55

    extra_points = []
    for point in points:
        extra_points.extend([
            point + direction * along_padding,
            point - direction * along_padding,
            point + normal * normal_padding,
            point - normal * normal_padding,
        ])

    points.extend(extra_points)
    min_x = min(point.x for point in points) - tick_padding
    max_x = max(point.x for point in points) + tick_padding
    min_y = min(point.y for point in points) - tick_padding
    max_y = max(point.y for point in points) + tick_padding
    return min_x, min_y, max_x, max_y


def _boxes_overlap(first, second):
    return not (
        first[2] < second[0]
        or second[2] < first[0]
        or first[3] < second[1]
        or second[3] < first[1]
    )


def _dimension_collision_bucket(direction, normal):
    if abs(direction.x) >= abs(direction.y):
        orientation = "horizontal"
    else:
        orientation = "vertical"

    if orientation == "horizontal":
        side = "top" if normal.y >= 0.0 else "bottom"
    else:
        side = "right" if normal.x >= 0.0 else "left"

    return orientation, side


def _append_truss_legend(content, legend):
    if not legend:
        return 0.0
    columns = 3
    label_width = 112.0
    cell_width = (PAGE_WIDTH - 2 * PAGE_MARGIN - label_width) / columns
    rows = math.ceil(len(legend) / columns)
    row_height = min(15.0, 180.0 / rows)
    font_size = min(10.0, row_height * 0.7)
    y = PAGE_HEIGHT - PAGE_MARGIN - 17.0
    content.append(_pdf_text_line(font_size, PAGE_MARGIN, y, "Legenda americane"))
    for index, (name, color) in enumerate(legend):
        row, column = divmod(index, columns)
        x = PAGE_MARGIN + label_width + column * cell_width
        baseline = y - row * row_height
        red, green, blue = color
        # Keep the entire catalogue name, even for long custom articles.
        size = min(font_size, (cell_width - 22.0) / max(1, len(name) * 0.65))
        content.extend([
            f"q {red:.4f} {green:.4f} {blue:.4f} rg",
            f"{x:.2f} {baseline - 1:.2f} 11 {font_size:.2f} re f Q",
            _pdf_text_line(round(size, 2), x + 16, baseline, name),
        ])
    # The first row already fits in the space below the page title.
    return (rows - 1) * row_height


def _page_content_stream(rendered_views, title, image_object_numbers, legend=None):
    labels = ("Front", "Left", "Top", "Iso")
    slot_width = (PAGE_WIDTH - (PAGE_MARGIN * 2.0) - PAGE_GUTTER) / 2.0
    slot_height = (PAGE_HEIGHT - (PAGE_MARGIN * 2.0) - TITLE_HEIGHT - PAGE_GUTTER) / 2.0
    xobject_entries = " ".join(
        f"/Im{index + 1} {object_number} 0 R"
        for index, object_number in enumerate(image_object_numbers)
    )

    content = [
        "q",
        f"BT /F1 18 Tf 36 566 Td ({_pdf_escape(title)}) Tj ET",
    ]
    slot_height -= _append_truss_legend(content, legend) / 2.0

    for index, label in enumerate(labels):
        column = index % 2
        row = 1 - (index // 2)
        x = PAGE_MARGIN + (slot_width + PAGE_GUTTER) * column
        y = PAGE_MARGIN + (slot_height + PAGE_GUTTER) * row
        image = rendered_views[label]
        display_label = "Side" if label == "Left" else label

        scale = min(slot_width / image["width"], (slot_height - 18.0) / image["height"])
        draw_width = image["width"] * scale
        draw_height = image["height"] * scale
        draw_x = x + (slot_width - draw_width) * 0.5
        draw_y = y + (slot_height - 18.0 - draw_height) * 0.5

        content.extend([
            "q",
            f"{draw_width:.2f} 0 0 {draw_height:.2f} {draw_x:.2f} {draw_y:.2f} cm",
            f"/Im{index + 1} Do",
            "Q",
            f"{x:.2f} {y:.2f} {slot_width:.2f} {slot_height:.2f} re S",
            f"BT /F1 10 Tf {x:.2f} {y + slot_height - 10.0:.2f} Td ({_pdf_escape(display_label)}) Tj ET",
        ])

    content.append("Q")
    return "\n".join(content), xobject_entries


def _write_pdf(filepath, pages, title, page_titles=None, bom_entries=None, details_data=None, profiler=None,
               page_legends=None):
    write_started_at = time.perf_counter()
    labels = ("Front", "Left", "Top", "Iso")
    object_entries = [None, None, None]
    page_object_numbers = []
    pending_pages = []
    next_object_number = 4

    layout_started_at = time.perf_counter()
    bom_streams = _bom_page_streams(title, bom_entries) if bom_entries is not None else []

    for bom_stream in bom_streams:
        page_object_number = next_object_number
        content_object_number = page_object_number + 1
        next_object_number = content_object_number + 1

        page_object_numbers.append(page_object_number)
        pending_pages.append((
            "bom",
            page_object_number,
            content_object_number,
            [],
            "",
            bom_stream,
            None,
        ))

    if details_data is not None:
        for detail_stream in _detail_page_streams(details_data):
            page_object_number = next_object_number
            content_object_number = page_object_number + 1
            next_object_number = content_object_number + 1

            page_object_numbers.append(page_object_number)
            pending_pages.append((
                "details",
                page_object_number,
                content_object_number,
                [],
                "",
                detail_stream,
                None,
            ))

    page_titles = page_titles or []
    for page_index, rendered_views in enumerate(pages, start=1):
        page_object_number = next_object_number
        content_object_number = page_object_number + 1
        image_object_numbers = [
            content_object_number + index + 1
            for index in range(len(labels))
        ]
        next_object_number = content_object_number + len(labels) + 1
        if page_index <= len(page_titles) and page_titles[page_index - 1]:
            page_title = page_titles[page_index - 1]
        else:
            page_title = title if len(pages) == 1 else f"{title} - Structure {page_index}"
        content_stream, xobject_entries = _page_content_stream(
            rendered_views,
            page_title,
            image_object_numbers,
            legend=page_legends[page_index - 1] if page_legends else None,
        )

        page_object_numbers.append(page_object_number)
        pending_pages.append((
            "views",
            page_object_number,
            content_object_number,
            image_object_numbers,
            xobject_entries,
            content_stream,
            rendered_views,
        ))
    if profiler is not None:
        profiler.record_since("pdf layout", layout_started_at)

    object_entries[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    page_refs = " ".join(f"{object_number} 0 R" for object_number in page_object_numbers)
    object_entries[1] = f"<< /Type /Pages /Kids [{page_refs}] /Count {len(page_object_numbers)} >>".encode("ascii")
    object_entries[2] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"

    stream_started_at = time.perf_counter()
    page_count = len(page_object_numbers)
    for page_index, (
        page_type,
        page_object_number,
        content_object_number,
        image_object_numbers,
        xobject_entries,
        content_stream,
        rendered_views,
    ) in enumerate(pending_pages, start=1):
        if page_type == "views":
            page_object = (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 842 595] "
                f"/Resources << /Font << /F1 3 0 R >> "
                f"/XObject << {xobject_entries} >> >> "
                f"/Contents {content_object_number} 0 R >>"
            ).encode("ascii")
        else:
            page_object = (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 842 595] "
                f"/Resources << /Font << /F1 3 0 R >> >> "
                f"/Contents {content_object_number} 0 R >>"
            ).encode("ascii")
        object_entries.append(page_object)
        content_stream = f"{content_stream}\n{_pdf_page_number_line(page_index, page_count)}"
        object_entries.append(_pdf_stream(content_stream))

        if page_type == "views":
            for label in labels:
                object_entries.append(_pdf_image_stream(rendered_views[label]))
    if profiler is not None:
        profiler.record_since("pdf image compression", stream_started_at)

    assembly_started_at = time.perf_counter()
    objects = [
        entry
        for entry in object_entries
        if entry is not None
    ]

    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode("ascii"))
        output.extend(obj)
        output.extend(b"\nendobj\n")

    xref_offset = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))

    output.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    if profiler is not None:
        profiler.record_since("pdf assembly", assembly_started_at)

    disk_write_started_at = time.perf_counter()
    with open(filepath, "wb") as handle:
        handle.write(output)
    if profiler is not None:
        profiler.record_since("pdf disk write", disk_write_started_at)
        profiler.record_since("pdf write total", write_started_at)


PDF_EXPORT_SETTINGS_KEY = "stagehand_pdf_drawing_export_settings"
PDF_EXPORT_DEFAULTS = {
    "include_material_list": True,
    "include_truss_details": True,
    "include_general_view": True,
    "dimension_mode": "NUMERIC",
    "include_general_dimensions": False,
    "include_dimensioned_views": True,
    "individual_truss_dimensions": False,
}


def _restore_pdf_export_settings(operator, scene):
    saved = scene.get(PDF_EXPORT_SETTINGS_KEY, {})
    if not hasattr(saved, "get"):
        saved = {}
    for name, default in PDF_EXPORT_DEFAULTS.items():
        value = saved.get(name, default)
        if name == "dimension_mode":
            operator.dimension_mode = value if value in ("NUMERIC", "COLORS") else default
            continue
        if not isinstance(value, (bool, int)) or value not in (0, 1):
            value = default
        setattr(operator, name, bool(value))


def _save_pdf_export_settings(operator, scene):
    # Scene custom properties survive add-on reloads and are stored in the .blend.
    scene[PDF_EXPORT_SETTINGS_KEY] = {
        name: getattr(operator, name) for name in PDF_EXPORT_DEFAULTS
    }


class STAGEHAND_OT_generate_pdf_drawings(bpy.types.Operator, ExportHelper):
    bl_idname = "stagehand.generate_pdf_drawings"
    bl_label = "Generate PDF Drawings"
    bl_description = "Generate a PDF page with front, left, top, and isometric scene views"
    bl_options = {'REGISTER'}

    filename_ext = ".pdf"
    filter_glob: bpy.props.StringProperty(
        default="*.pdf",
        options={'HIDDEN'},
    )
    include_material_list: bpy.props.BoolProperty(
        name="Elenco materiale",
        description="Include l'elenco completo del materiale visibile",
        default=PDF_EXPORT_DEFAULTS["include_material_list"],
    )
    include_truss_details: bpy.props.BoolProperty(
        name="Dettaglio americane",
        description="Include lunghezze, cubi e ferramenta delle americane",
        default=PDF_EXPORT_DEFAULTS["include_truss_details"],
    )
    include_general_view: bpy.props.BoolProperty(
        name="Vista generale",
        description="Include le quattro viste generali dell'intera scena",
        default=PDF_EXPORT_DEFAULTS["include_general_view"],
    )
    dimension_mode: bpy.props.EnumProperty(
        name="Tipo di quota",
        items=(
            ('NUMERIC', "Numerico", "Disegna le misure delle strutture"),
            ('COLORS', "Colori", "Colora le americane per articolo e aggiunge la legenda alle viste"),
        ),
        default=PDF_EXPORT_DEFAULTS["dimension_mode"],
    )
    include_general_dimensions: bpy.props.BoolProperty(
        name="Disegna quote sulla vista generale",
        description="Disegna le quote di tutte le singole strutture nelle quattro viste generali",
        default=PDF_EXPORT_DEFAULTS["include_general_dimensions"],
    )
    include_dimensioned_views: bpy.props.BoolProperty(
        name="Viste quotate",
        description="Include le quattro viste quotate di ogni struttura",
        default=PDF_EXPORT_DEFAULTS["include_dimensioned_views"],
    )
    individual_truss_dimensions: bpy.props.BoolProperty(
        name="Quota le americane singole",
        description="Quota ogni modulo separatamente, senza sommare le americane collegate, in tutte le viste",
        default=PDF_EXPORT_DEFAULTS["individual_truss_dimensions"],
    )

    def draw(self, context):
        del context
        layout = self.layout
        layout.label(text="Contenuto PDF")
        column = layout.column(align=True)
        column.prop(self, "include_material_list")
        column.prop(self, "include_truss_details")
        column.prop(self, "include_general_view")
        layout.separator()
        layout.prop(self, "dimension_mode")
        if self.dimension_mode == 'COLORS':
            return
        column = layout.column(align=True)
        general_dimensions_row = column.row()
        general_dimensions_row.enabled = self.include_general_view
        general_dimensions_row.prop(self, "include_general_dimensions")
        column.prop(self, "include_dimensioned_views")
        truss_dimensions_row = column.row()
        truss_dimensions_row.enabled = self.include_dimensioned_views or (
            self.include_general_view and self.include_general_dimensions
        )
        truss_dimensions_row.prop(self, "individual_truss_dimensions")

    def invoke(self, context, event):
        _restore_pdf_export_settings(self, context.scene)
        if not self.filepath:
            blend_path = bpy.data.filepath
            base_directory = Path(blend_path).parent if blend_path else Path.home()
            self.filepath = str(base_directory / _pdf_filename_for_project(_project_name()))

        return ExportHelper.invoke(self, context, event)

    def execute(self, context):
        if getattr(self, "_pdf_steps", None) is not None:
            self.report({'WARNING'}, "PDF generation is already running")
            return {'CANCELLED'}

        _save_pdf_export_settings(self, context.scene)
        include_structure_views = self.dimension_mode == 'COLORS' or self.include_dimensioned_views
        if not any((
            self.include_material_list,
            self.include_truss_details,
            self.include_general_view,
            include_structure_views,
        )):
            self.report({'ERROR'}, "Select at least one PDF section")
            return {'CANCELLED'}

        visible_objects = _visible_mesh_objects(context)
        if not visible_objects:
            self.report({'ERROR'}, "No visible mesh objects found for PDF drawings")
            return {'CANCELLED'}

        structure_groups = []
        if include_structure_views:
            structure_objects = [obj for obj in visible_objects if _is_structure_object(obj)]
            structure_groups = _connected_structure_groups(structure_objects)

        render_page_count = len(structure_groups) + (1 if self.include_general_view else 0)
        if render_page_count == 0 and not (
            self.include_material_list or self.include_truss_details
        ):
            self.report({'ERROR'}, "No visible structure objects found for dimensioned views")
            return {'CANCELLED'}

        conversion_workers = min(render_page_count * 4, PDF_MAX_CONVERSION_WORKERS)
        self._pdf_started_at = time.perf_counter()
        self._pdf_profiler = _PdfPhaseProfiler()
        self._pdf_conversion_executor = (
            ThreadPoolExecutor(max_workers=conversion_workers)
            if conversion_workers > 0
            else None
        )
        self._pdf_timer = context.window_manager.event_timer_add(0.01, window=context.window)
        self._pdf_steps = self._generate_pdf_steps(context, visible_objects, structure_groups)
        self._pdf_last_step_finished_at = time.perf_counter()
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        progress = getattr(self, "_pdf_progress", None)
        if progress is not None:
            progress.update_mouse(event)

        if event.type == 'ESC':
            self._cancel_pdf_generation(context, "PDF generation cancelled")
            return {'CANCELLED'}

        if event.type != 'TIMER':
            return {'PASS_THROUGH'}

        event_timer = getattr(event, "timer", None)
        if event_timer is not None and event_timer != getattr(self, "_pdf_timer", None):
            return {'PASS_THROUGH'}

        profiler = getattr(self, "_pdf_profiler", None)
        step_started_at = time.perf_counter()
        last_step_finished_at = getattr(self, "_pdf_last_step_finished_at", None)
        if profiler is not None:
            profiler.count("modal timer ticks")
            if last_step_finished_at is not None:
                profiler.record("modal idle gap", max(0.0, step_started_at - last_step_finished_at))

        try:
            next(self._pdf_steps)
        except StopIteration:
            elapsed = time.perf_counter() - getattr(self, "_pdf_started_at", time.perf_counter())
            profiler = getattr(self, "_pdf_profiler", _PdfPhaseProfiler())
            self._finish_pdf_generation(context)
            profile_summary = profiler.summary()
            count_summary = profiler.count_summary()
            slow_view_summary = profiler.slow_view_summary()
            slow_structure_summary = profiler.slow_structure_summary()
            self.report({'INFO'}, f"PDF drawings created in {elapsed:.1f} seconds: {os.path.basename(self.filepath)}")
            self.report({'INFO'}, f"PDF timing: {profile_summary}")
            self.report({'INFO'}, f"PDF counts: {count_summary}")
            print(f"Stagehand PDF timing: total {elapsed:.1f}s; {profile_summary}")
            print(f"Stagehand PDF counts: {count_summary}")
            print(f"Stagehand PDF slow renders: {slow_view_summary}")
            print(f"Stagehand PDF slow structures: {slow_structure_summary}")
            conflict_views = profiler.counts.get("views with dimension conflicts", 0)
            if conflict_views:
                self.report({'WARNING'}, f"PDF created: review dimension placement in {conflict_views} views")
            return {'FINISHED'}
        except Exception as exc:
            self._cancel_pdf_generation(context, f"Unable to generate PDF drawings: {exc}")
            return {'CANCELLED'}

        self._pdf_last_step_finished_at = time.perf_counter()
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        self._cancel_pdf_generation(context, "PDF generation cancelled")

    def _finish_pdf_generation(self, context):
        self._remove_pdf_timer(context)
        self._shutdown_pdf_conversion_executor(wait=False)
        self._pdf_steps = None
        self._pdf_progress = None
        self._pdf_profiler = None
        self._pdf_last_step_finished_at = None

    def _cancel_pdf_generation(self, context, message):
        pdf_steps = getattr(self, "_pdf_steps", None)
        if pdf_steps is not None:
            pdf_steps.close()
            self._pdf_steps = None

        self._remove_pdf_timer(context)
        self._shutdown_pdf_conversion_executor(wait=False, cancel_futures=True)
        self._pdf_progress = None
        self._pdf_profiler = None
        self._pdf_last_step_finished_at = None
        self.report({'ERROR'}, message)

    def _remove_pdf_timer(self, context):
        pdf_timer = getattr(self, "_pdf_timer", None)
        if pdf_timer is not None:
            context.window_manager.event_timer_remove(pdf_timer)
            self._pdf_timer = None

    def _shutdown_pdf_conversion_executor(self, wait=True, cancel_futures=False):
        conversion_executor = getattr(self, "_pdf_conversion_executor", None)
        if conversion_executor is not None:
            profiler = getattr(self, "_pdf_profiler", None)
            shutdown_started_at = time.perf_counter()
            conversion_executor.shutdown(wait=wait, cancel_futures=cancel_futures)
            if profiler is not None:
                profiler.record_since("conversion executor shutdown", shutdown_started_at)
            self._pdf_conversion_executor = None

    def _generate_pdf_steps(self, context, visible_objects, structure_groups):
        scene = context.scene
        render_page_count = len(structure_groups) + (1 if self.include_general_view else 0)
        progress = _ProgressReporter(
            context,
            PDF_PROGRESS_METADATA_STEPS + (render_page_count * 4) + PDF_PROGRESS_WRITE_STEPS,
        )
        profiler = getattr(self, "_pdf_profiler", None)
        conversion_executor = getattr(self, "_pdf_conversion_executor", None)
        color_mode = getattr(self, "dimension_mode", "NUMERIC") == "COLORS"
        individual_truss_dimensions = getattr(self, "individual_truss_dimensions", False)
        self._pdf_progress = progress

        original_camera = scene.camera
        original_filepath = scene.render.filepath
        original_resolution = (scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage)
        original_format = scene.render.image_settings.file_format
        original_color_mode = scene.render.image_settings.color_mode
        original_engine = scene.render.engine
        original_film_transparent = scene.render.film_transparent
        original_freestyle = _capture_freestyle_settings(scene, context.view_layer)
        original_world_color = scene.world.color[:] if scene.world is not None else None
        original_view_settings = _capture_attributes(
            scene.view_settings,
            ("view_transform", "look", "exposure", "gamma"),
        )
        original_shading = _capture_attributes(
            getattr(scene.display, "shading", None),
            (
                "type",
                "color_type",
                "single_color",
                "background_type",
                "background_color",
                "light",
                "show_xray",
                "xray_alpha",
                "show_wireframes",
                "wireframe_opacity",
                "show_object_outline",
                "object_outline_color",
            ),
        )

        rendered_pages = []
        page_titles = []
        page_legends = []
        truss_materials = {}
        object_materials = {}
        temporary_line_objects = []
        surface_material = None
        original_hide_render = []

        try:
            progress.begin("Preparing PDF drawing data")
            if profiler is not None:
                profiler.count("structures", len(structure_groups))
                profiler.count("views", render_page_count * 4)
            yield
            data_started_at = time.perf_counter()
            bom_entries = (
                _collect_bom_entries(visible_objects)
                if self.include_material_list
                else None
            )
            details_data = (
                _collect_structure_details(visible_objects)
                if self.include_truss_details
                else None
            )
            if profiler is not None:
                profiler.record_since("drawing data", data_started_at)
            progress.advance(message="PDF drawing data ready")
            yield

            if render_page_count > 0:
                render_config_started_at = time.perf_counter()
                if color_mode:
                    color_map = _truss_color_map(visible_objects)
                    for obj, (_, color) in color_map.items():
                        if color not in truss_materials:
                            truss_materials[color] = _create_surface_material((*color, 1.0))
                        object_materials[obj] = truss_materials[color]
                scene.render.resolution_x = RENDER_WIDTH
                scene.render.resolution_y = RENDER_HEIGHT
                scene.render.resolution_percentage = 100
                scene.render.image_settings.file_format = 'PNG'

                _set_render_engine(scene)
                _configure_line_render(scene, context.view_layer)
                if profiler is not None:
                    profiler.record_since("render config", render_config_started_at)
            temp_directory_started_at = time.perf_counter()
            with tempfile.TemporaryDirectory() as temp_directory:
                if self.include_general_view:
                    general_view_started_at = time.perf_counter()
                    general_page_title = f"{_project_name()} - Vista generale"
                    general_temp_directory = Path(temp_directory) / "general"
                    general_temp_directory.mkdir(exist_ok=True)
                    line_objects_started_at = time.perf_counter()
                    temporary_line_objects, surface_material, original_hide_render = _create_line_render_objects(
                        scene,
                        visible_objects,
                        visible_objects,
                        object_materials=object_materials,
                    )
                    if profiler is not None:
                        profiler.record_since("line object setup", line_objects_started_at)
                        profiler.count("line objects", len(temporary_line_objects))

                    general_center, _general_dimensions = _object_bounds(visible_objects)
                    general_rotation = Matrix.Identity(3)
                    general_dimension_candidates = (
                        _build_general_dimension_candidates(
                            visible_objects, individual_truss_dimensions=individual_truss_dimensions,
                        )
                        if not color_mode and self.include_general_dimensions
                        else []
                    )
                    general_rendered_views = {}

                    try:
                        for view_name in ("Front", "Left", "Top", "Iso"):
                            progress.set_message(f"Rendering general view: {view_name}")
                            yield
                            general_rendered_views[view_name] = _render_view(
                                context,
                                view_name,
                                general_center,
                                visible_objects,
                                general_dimension_candidates,
                                general_rotation,
                                general_temp_directory,
                                profiler=profiler,
                                conversion_executor=conversion_executor,
                                profile_label=f"general {view_name}",
                                color_mode=color_mode,
                            )
                            progress.advance(message=f"Rendered general view: {view_name}")
                    finally:
                        line_cleanup_started_at = time.perf_counter()
                        _remove_line_render_objects(temporary_line_objects, surface_material, original_hide_render)
                        if profiler is not None:
                            profiler.record_since("line object cleanup", line_cleanup_started_at)
                        temporary_line_objects = []
                        surface_material = None
                        original_hide_render = []

                    if profiler is not None:
                        profiler.record_structure("general view", time.perf_counter() - general_view_started_at)
                    page_titles.append(general_page_title)
                    if color_mode:
                        page_legends.append(_truss_legend(visible_objects, color_map))
                    rendered_pages.append(general_rendered_views)
                    yield

                for group_index, group_objects in enumerate(structure_groups, start=1):
                    structure_total_started_at = time.perf_counter()
                    page_title = _structure_collection_name(group_objects, f"{_project_name()} - Structure {group_index}")
                    page_temp_directory = Path(temp_directory) / f"structure_{group_index}"
                    page_temp_directory.mkdir(exist_ok=True)
                    line_objects_started_at = time.perf_counter()
                    temporary_line_objects, surface_material, original_hide_render = _create_line_render_objects(
                        scene,
                        group_objects,
                        visible_objects,
                        object_materials=object_materials,
                    )
                    if profiler is not None:
                        profiler.record_since("line object setup", line_objects_started_at)
                        profiler.count("line objects", len(temporary_line_objects))
                    structure_started_at = time.perf_counter()
                    group_center, _group_dimensions = _object_bounds(group_objects)
                    group_rotation = _structure_rotation(group_objects)
                    group_dimension_candidates = []
                    if not color_mode:
                        group_segments = _build_structure_segments(
                            group_objects, individual_truss_dimensions=individual_truss_dimensions,
                        )
                        group_dimension_candidates = _build_dimension_candidates(
                            group_segments, group_rotation,
                            color=_structure_dimension_color(group_index - 1),
                        )
                    if profiler is not None:
                        profiler.record_since("structure prep", structure_started_at)
                    rendered_views = {}

                    try:
                        for view_name in ("Front", "Left", "Top", "Iso"):
                            progress.set_message(
                                f"Rendering structure {group_index}/{len(structure_groups)}: {view_name}"
                            )
                            yield
                            rendered_views[view_name] = _render_view(
                                context,
                                view_name,
                                group_center,
                                group_objects,
                                group_dimension_candidates,
                                group_rotation,
                                page_temp_directory,
                                profiler=profiler,
                                conversion_executor=conversion_executor,
                                profile_label=f"structure {group_index} {view_name}",
                                color_mode=color_mode,
                            )
                            progress.advance(
                                message=f"Rendered structure {group_index}/{len(structure_groups)}: {view_name}"
                            )
                    finally:
                        line_cleanup_started_at = time.perf_counter()
                        _remove_line_render_objects(temporary_line_objects, surface_material, original_hide_render)
                        if profiler is not None:
                            profiler.record_since("line object cleanup", line_cleanup_started_at)
                        temporary_line_objects = []
                        surface_material = None
                        original_hide_render = []

                    if profiler is not None:
                        profiler.record_structure(f"structure {group_index}", time.perf_counter() - structure_total_started_at)
                    page_titles.append(page_title)
                    if color_mode:
                        page_legends.append(_truss_legend(group_objects, color_map))
                    rendered_pages.append(rendered_views)
                    yield
            if profiler is not None:
                profiler.record_since("temporary directory total", temp_directory_started_at)

            progress.set_message("Writing PDF file")
            yield
            progress.set_message("Finishing image conversion")
            yield
            _resolve_rendered_pages(rendered_pages, profiler=profiler)
            progress.set_message("Writing PDF file")
            yield
            _write_pdf(
                self.filepath,
                rendered_pages,
                _project_name(),
                page_titles=page_titles,
                page_legends=page_legends,
                bom_entries=bom_entries,
                details_data=details_data,
                profiler=profiler,
            )
            progress.advance(message="PDF file written")
            yield
        finally:
            progress_finish_started_at = time.perf_counter()
            progress.finish()
            if profiler is not None:
                profiler.record_since("progress finish", progress_finish_started_at)
            self._pdf_progress = None
            final_line_cleanup_started_at = time.perf_counter()
            _remove_line_render_objects(temporary_line_objects, surface_material, original_hide_render)
            _remove_temporary_render_objects((), truss_materials.values())
            if profiler is not None:
                profiler.record_since("final line cleanup", final_line_cleanup_started_at)
            restore_started_at = time.perf_counter()
            scene.camera = original_camera
            scene.render.filepath = original_filepath
            scene.render.resolution_x = original_resolution[0]
            scene.render.resolution_y = original_resolution[1]
            scene.render.resolution_percentage = original_resolution[2]
            scene.render.image_settings.file_format = original_format
            scene.render.image_settings.color_mode = original_color_mode
            scene.render.film_transparent = original_film_transparent
            scene.render.engine = original_engine
            _restore_freestyle_settings(scene, context.view_layer, original_freestyle)
            if scene.world is not None and original_world_color is not None:
                scene.world.color = original_world_color
            _restore_attributes(scene.view_settings, original_view_settings)
            _restore_attributes(getattr(scene.display, "shading", None), original_shading)
            if profiler is not None:
                profiler.record_since("render state restore", restore_started_at)


classes = (
    STAGEHAND_OT_generate_pdf_drawings,
)


def register():
    for cls in classes:
        safe_register_class(cls)


def unregister():
    for cls in reversed(classes):
        safe_unregister_class(cls)
