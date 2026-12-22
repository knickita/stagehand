import bpy
import uuid

from .LinkTypes import default_link_allow_rotations, get_compatible_link_types, link_type_label
from .RegistrationUtils import (
    safe_define_property,
    safe_register_class,
    safe_remove_keymaps,
    safe_remove_property,
    safe_unregister_class,
)


addon_keymaps = []
RECIPE_EXTRA_LINKS_KEY = "stagehand_recipe_extra_link_indices"
AUDIO_SOURCE_TAG = "audiosource"
_audio_multi_edit_suppression = 0
_audio_band_update_suppression = False


def _enforce_audio_frequency_range(stagehand, property_name):
    global _audio_band_update_suppression

    if stagehand.audioHighpass <= stagehand.audioLowpass:
        return
    _audio_band_update_suppression = True
    try:
        if property_name == "audioHighpass":
            stagehand.audioHighpass = stagehand.audioLowpass
        else:
            stagehand.audioLowpass = stagehand.audioHighpass
    finally:
        _audio_band_update_suppression = False


def _stagehand_has_tag(stagehand, tag):
    normalized_tag = str(tag).strip().lower()
    return any(
        str(tag_item.value).strip().lower() == normalized_tag
        for tag_item in stagehand.tags
    )


def _selected_audio_source_objects(context):
    if context is None:
        return []
    return [
        obj
        for obj in getattr(context, "selected_objects", ())
        if getattr(obj, "stagehand", None) is not None
        and obj.stagehand.is_stagehand_object
        and _stagehand_has_tag(obj.stagehand, AUDIO_SOURCE_TAG)
    ]


def _tag_view3d_redraw(context):
    window_manager = getattr(context, "window_manager", None)
    if window_manager is None:
        return
    for window in window_manager.windows:
        screen = window.screen
        if screen is None:
            continue
        for area in screen.areas:
            if area.type in {'VIEW_3D', 'PROPERTIES', 'NODE_EDITOR'}:
                area.tag_redraw()


def apply_audio_value(context, targets, property_name, value, *, owner=None):
    global _audio_multi_edit_suppression
    _audio_multi_edit_suppression += 1
    try:
        for target in targets:
            if target != owner:
                setattr(target.stagehand, property_name, value)
    finally:
        _audio_multi_edit_suppression -= 1
    _tag_view3d_redraw(context)


def _make_audio_multi_edit_update(property_name):
    def update(stagehand, context):
        if _audio_band_update_suppression:
            return
        if property_name in {"audioHighpass", "audioLowpass"}:
            _enforce_audio_frequency_range(stagehand, property_name)
        if _audio_multi_edit_suppression or context is None:
            return
        owner = getattr(stagehand, "id_data", None)
        if owner is None or not _stagehand_has_tag(stagehand, AUDIO_SOURCE_TAG):
            return
        if getattr(getattr(context, "area", None), "type", None) == 'NODE_EDITOR':
            from . import AudioManagement
            targets = AudioManagement.sidebar_audio_sources(context, owner)
        else:
            if owner != getattr(context, "active_object", None):
                return
            targets = _selected_audio_source_objects(context)

        value = getattr(stagehand, property_name)
        if hasattr(value, "to_list") or not isinstance(value, (bool, int, float, str)):
            try:
                value = tuple(value)
            except TypeError:
                pass

        apply_audio_value(context, targets, property_name, value, owner=owner)

    return update


class StagehandTagItem(bpy.types.PropertyGroup):
    value: bpy.props.StringProperty(
        name="Tag",
        default="",
    )


class StagehandLinkItem(bpy.types.PropertyGroup):
    uid: bpy.props.StringProperty(
        name="UID",
        default="",
        options={'HIDDEN'},
    )

    type: bpy.props.IntProperty(
        name="Type",
        default=0,
    )

    phase: bpy.props.IntProperty(name="Phase", default=0, min=0, max=3)

    allowRotations: bpy.props.StringProperty(
        name="Allow Rotations",
        default="none",
    )

    cylindricalType: bpy.props.BoolProperty(
        name="Cylindrical Type",
        default=False,
    )

    planeType: bpy.props.BoolProperty(
        name="Plane Type",
        default=False,
    )

    displayRadius: bpy.props.FloatProperty(
        name="Display Radius",
        default=0.0,
    )

    length: bpy.props.FloatProperty(
        name="Length",
        default=0.0,
    )

    width: bpy.props.FloatProperty(
        name="Width",
        default=0.0,
    )

    anchorForCables: bpy.props.BoolProperty(
        name="Anchor For Cables",
        default=False,
    )

    posDir: bpy.props.FloatVectorProperty(
        name="Position and Direction",
        size=7,
        default=(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    )

    connectedObjectUid: bpy.props.StringProperty(
        name="Connected Object UID",
        default="",
        options={'HIDDEN'},
    )

    connectedLinkUid: bpy.props.StringProperty(
        name="Connected Link UID",
        default="",
        options={'HIDDEN'},
    )

    connectedLinkIndex: bpy.props.IntProperty(
        name="Connected Link Index",
        default=-1,
        options={'HIDDEN'},
    )


class StagehandObject(bpy.types.PropertyGroup):
    is_stagehand_object: bpy.props.BoolProperty(
        name="Is Stagehand Object",
        default=False,
        options={'HIDDEN'},
    )

    asset_id: bpy.props.IntProperty(
        name="Asset ID",
        default=0,
        options={'HIDDEN'},
    )

    uid: bpy.props.StringProperty(
        name="UID",
        default="",
        options={'HIDDEN'},
    )

    catalogueName: bpy.props.StringProperty(
        name="Catalogue Name",
        default="",
    )

    watt: bpy.props.FloatProperty(
        name="Watt",
        description="Power draw for this Stagehand object",
        default=0.0,
        min=0.0,
    )

    audioSplAtOneMeter: bpy.props.FloatProperty(
        name="SPL at 1 m",
        description="Sound pressure level produced at one metre",
        default=100.0,
        min=0.0,
        max=220.0,
        unit='NONE',
        update=_make_audio_multi_edit_update("audioSplAtOneMeter"),
    )

    audioDelayMeters: bpy.props.FloatProperty(
        name="Delay",
        description="Acoustic delay expressed as an equivalent distance in metres",
        default=0.0,
        min=0.0,
        unit='LENGTH',
        update=_make_audio_multi_edit_update("audioDelayMeters"),
    )

    audioHighpass: bpy.props.FloatProperty(
        name="Highpass (Hz)",
        description="Lowest emitted frequency; cannot exceed lowpass",
        default=20.0,
        min=20.0,
        max=20000.0,
        update=_make_audio_multi_edit_update("audioHighpass"),
    )

    audioLowpass: bpy.props.FloatProperty(
        name="Lowpass (Hz)",
        description="Highest emitted frequency; cannot fall below highpass",
        default=20000.0,
        min=20.0,
        max=20000.0,
        update=_make_audio_multi_edit_update("audioLowpass"),
    )

    audioReversePolarity: bpy.props.BoolProperty(
        name="Reverse Polarity",
        default=False,
        update=_make_audio_multi_edit_update("audioReversePolarity"),
    )

    audioMuted: bpy.props.BoolProperty(
        name="Muted",
        default=False,
        update=_make_audio_multi_edit_update("audioMuted"),
    )

    audioSolo: bpy.props.BoolProperty(
        name="Solo",
        description="Only soloed sources contribute while any Solo is on. Mute takes priority",
        default=False,
        update=_make_audio_multi_edit_update("audioSolo"),
    )

    audioAttenuation: bpy.props.FloatProperty(
        name="Attenuation",
        description="Gain or attenuation applied to this source in dB",
        default=0.0,
        min=-120.0,
        max=0.0,
        update=_make_audio_multi_edit_update("audioAttenuation"),
    )

    audioOmnidirectional: bpy.props.BoolProperty(
        name="Omnidirectional",
        default=False,
        update=_make_audio_multi_edit_update("audioOmnidirectional"),
    )

    # Retained for compatibility with saved files; ignored by acoustic prediction.
    audioPhaseMode: bpy.props.EnumProperty(
        name="Orientation Phase",
        description="How source orientation affects acoustic polarity",
        items=(
            ('NONE', "None", "Orientation does not affect phase"),
            (
                'HEMISPHERE',
                "Hemisphere",
                "The two sides of the phase axis have opposite polarity",
            ),
        ),
        default='NONE',
        update=_make_audio_multi_edit_update("audioPhaseMode"),
    )

    audioPhaseAxis: bpy.props.FloatVectorProperty(
        name="Phase Axis",
        description="Local acoustic axis used by the orientation phase model",
        size=3,
        default=(0.0, -1.0, 0.0),
        subtype='DIRECTION',
        update=_make_audio_multi_edit_update("audioPhaseAxis"),
    )

    audioHorizontalDispersion: bpy.props.FloatProperty(
        name="Horizontal Dispersion (deg)",
        default=100.0,
        min=0.1,
        max=360.0,
        update=_make_audio_multi_edit_update("audioHorizontalDispersion"),
    )

    audioVerticalDispersion: bpy.props.FloatProperty(
        name="Vertical Dispersion (deg)",
        default=15.0,
        min=0.1,
        max=180.0,
        update=_make_audio_multi_edit_update("audioVerticalDispersion"),
    )

    audioNearDispersionDistance: bpy.props.FloatProperty(
        name="Near Plane Distance",
        default=0.0,
        min=0.0,
        unit='LENGTH',
        update=_make_audio_multi_edit_update("audioNearDispersionDistance"),
    )

    audioDispersionPlaneSize: bpy.props.FloatVectorProperty(
        name="Near Plane Size",
        size=2,
        default=(0.6, 0.26),
        min=0.0,
        unit='LENGTH',
        update=_make_audio_multi_edit_update("audioDispersionPlaneSize"),
    )

    audioSourceOffset: bpy.props.FloatVectorProperty(
        name="Acoustic Origin",
        size=3,
        default=(0.0, 0.0, -0.127),
        unit='LENGTH',
        update=_make_audio_multi_edit_update("audioSourceOffset"),
    )

    tags: bpy.props.CollectionProperty(type=StagehandTagItem)
    links: bpy.props.CollectionProperty(type=StagehandLinkItem)


def _clear_collection(collection):
    while collection:
        collection.remove(len(collection) - 1)


def _round_link_float(value):
    return round(float(value), 6)


def _normalize_link_rotation_mode(value):
    value = str(value or "none").strip().lower()
    if value not in {"none", "90", "free"}:
        return "none"
    return value


def _link_signature(type_value, cylindrical_type, plane_type, display_radius, length, width, pos_dir):
    return (
        int(type_value),
        bool(cylindrical_type),
        bool(plane_type),
        _round_link_float(display_radius),
        _round_link_float(length),
        _round_link_float(width),
        tuple(_round_link_float(value) for value in pos_dir),
    )


def _catalogue_link_signature(link_data):
    return _link_signature(
        link_data.get("type", 0),
        link_data.get("cylindricaltype", False),
        link_data.get("planetype", link_data.get("planeType", False)),
        link_data.get("displayradius", 0.0),
        link_data.get("length", 0.0),
        link_data.get("width", 0.0),
        link_data.get("posdir", ()),
    )


def _snapshot_stagehand_links(links):
    snapshots = []

    for index, link in enumerate(links):
        snapshots.append(
            {
                "index": index,
                "uid": str(link.uid),
                "type": int(link.type),
                "phase": int(link.phase),
                "allowRotations": str(getattr(link, "allowRotations", "none")),
                "cylindricalType": bool(link.cylindricalType),
                "planeType": bool(link.planeType),
                "displayRadius": float(link.displayRadius),
                "length": float(link.length),
                "width": float(link.width),
                "anchorForCables": bool(link.anchorForCables),
                "posDir": tuple(float(value) for value in link.posDir),
                "connectedObjectUid": str(link.connectedObjectUid),
                "connectedLinkUid": str(link.connectedLinkUid),
                "connectedLinkIndex": int(link.connectedLinkIndex),
            }
        )

    return snapshots


def _snapshot_link_signature(snapshot):
    return _link_signature(
        snapshot["type"],
        snapshot["cylindricalType"],
        snapshot["planeType"],
        snapshot["displayRadius"],
        snapshot["length"],
        snapshot["width"],
        snapshot["posDir"],
    )


def _pop_preserved_link_state(link_states, link_data, link_index):
    target_signature = _catalogue_link_signature(link_data)

    for candidate_index, candidate in enumerate(link_states):
        if candidate["index"] != link_index:
            continue
        if _snapshot_link_signature(candidate) == target_signature:
            return link_states.pop(candidate_index)

    for candidate_index, candidate in enumerate(link_states):
        if _snapshot_link_signature(candidate) == target_signature:
            return link_states.pop(candidate_index)

    for candidate_index, candidate in enumerate(link_states):
        if candidate["index"] == link_index:
            return link_states.pop(candidate_index)

    return None


def ensure_stagehand_uid(obj):
    if not obj.stagehand.uid:
        obj.stagehand.uid = str(uuid.uuid4())
    return obj.stagehand.uid


def ensure_stagehand_link_uid(link):
    if not link.uid:
        link.uid = str(uuid.uuid4())
    return link.uid


def _apply_stagehand_link_data(link_item, link_data, preserved_state=None):
    if preserved_state is not None and preserved_state["uid"]:
        link_item.uid = preserved_state["uid"]

    ensure_stagehand_link_uid(link_item)
    link_item.type = int(link_data.get("type", 0))
    phase = link_data.get("phase", 0)
    link_item.phase = int(phase) if phase in (1, 2, 3) else 0
    link_item.allowRotations = _normalize_link_rotation_mode(
        link_data.get("allowrotations", default_link_allow_rotations(link_item.type))
    )
    link_item.cylindricalType = bool(link_data.get("cylindricaltype", False))
    link_item.planeType = bool(link_data.get("planetype", link_data.get("planeType", False)))
    link_item.displayRadius = float(link_data.get("displayradius", 0.0))
    link_item.length = float(link_data.get("length", 0.0))
    link_item.width = float(link_data.get("width", 0.0))
    link_item.anchorForCables = bool(
        (link_item.cylindricalType and link_item.length > 0.0)
        or link_item.planeType
    )

    pos_dir = tuple(float(value) for value in link_data.get("posdir", []))
    if len(pos_dir) == 7:
        link_item.posDir = pos_dir

    if preserved_state is None:
        link_item.connectedObjectUid = ""
        link_item.connectedLinkUid = ""
        link_item.connectedLinkIndex = -1
        return

    link_item.connectedObjectUid = preserved_state["connectedObjectUid"]
    link_item.connectedLinkUid = preserved_state["connectedLinkUid"]
    link_item.connectedLinkIndex = preserved_state["connectedLinkIndex"]


def _apply_stagehand_catalogue_data(obj, asset_data=None, preserve_links=False):
    stagehand = obj.stagehand
    stagehand.is_stagehand_object = True
    ensure_stagehand_uid(obj)

    preserved_link_states = []
    preserved_recipe_links = []
    if preserve_links and asset_data is not None:
        extra_indices = set(obj.get(RECIPE_EXTRA_LINKS_KEY, ()))
        snapshots = _snapshot_stagehand_links(stagehand.links)
        if stagehand.asset_id == int(asset_data["uniqueId"]):
            preserved_recipe_links = [
                state for state in snapshots if state["index"] in extra_indices
            ]
        preserved_link_states = [
            state for state in snapshots if state["index"] not in extra_indices
        ]
    if RECIPE_EXTRA_LINKS_KEY in obj:
        del obj[RECIPE_EXTRA_LINKS_KEY]

    if asset_data is None:
        stagehand.asset_id = 0
        stagehand.catalogueName = ""
        stagehand.watt = 0.0
        stagehand.audioSplAtOneMeter = 100.0
        stagehand.audioDelayMeters = 0.0
        stagehand.audioReversePolarity = False
        stagehand.audioMuted = False
        stagehand.audioSolo = False
        stagehand.audioAttenuation = 0.0
        stagehand.audioOmnidirectional = False
        stagehand.audioLowpass = 20000.0
        stagehand.audioHighpass = 20.0
        stagehand.audioPhaseMode = 'NONE'
        stagehand.audioPhaseAxis = (0.0, -1.0, 0.0)
        stagehand.audioHorizontalDispersion = 100.0
        stagehand.audioVerticalDispersion = 15.0
        stagehand.audioNearDispersionDistance = 0.0
        stagehand.audioDispersionPlaneSize = (0.6, 0.26)
        stagehand.audioSourceOffset = (0.0, 0.0, -0.127)
        _clear_collection(stagehand.tags)
        _clear_collection(stagehand.links)
        return

    stagehand.asset_id = int(asset_data["uniqueId"])
    stagehand.catalogueName = asset_data.get("name", "")
    stagehand.watt = float(asset_data.get("watt", 0.0))

    audio_data = asset_data.get("audio", {})
    stagehand.audioHighpass = 20.0
    stagehand.audioLowpass = float(audio_data.get("lowpass", 20000.0))
    stagehand.audioHighpass = float(audio_data.get("highpass", 20.0))
    stagehand.audioSplAtOneMeter = float(audio_data.get("splAtOneMeter", 100.0))
    stagehand.audioDelayMeters = float(audio_data.get("delayMeters", 0.0))
    stagehand.audioReversePolarity = bool(audio_data.get("reversePolarity", False))
    stagehand.audioMuted = bool(audio_data.get("muted", False))
    stagehand.audioSolo = False
    stagehand.audioAttenuation = float(audio_data.get("attenuation", 0.0))
    stagehand.audioOmnidirectional = bool(audio_data.get("omnidirectional", False))
    phase_mode = str(audio_data.get("phaseMode", "none")).strip().upper()
    if phase_mode not in {'NONE', 'HEMISPHERE'}:
        phase_mode = 'NONE'
    stagehand.audioPhaseMode = phase_mode
    phase_axis = tuple(
        float(value) for value in audio_data.get("phaseAxis", (0.0, -1.0, 0.0))
    )
    if len(phase_axis) == 3:
        stagehand.audioPhaseAxis = phase_axis
    stagehand.audioHorizontalDispersion = float(
        audio_data.get("horizontalDispersion", 100.0)
    )
    stagehand.audioVerticalDispersion = float(
        audio_data.get("verticalDispersion", 15.0)
    )
    stagehand.audioNearDispersionDistance = float(
        audio_data.get("nearDispersionPlaneDistance", 0.0)
    )
    dispersion_size = tuple(
        float(value) for value in audio_data.get("dispersionPlaneSize", (0.6, 0.26))
    )
    if len(dispersion_size) == 2:
        stagehand.audioDispersionPlaneSize = dispersion_size
    source_offset = tuple(
        float(value) for value in audio_data.get("sourceOffset", (0.0, 0.0, -0.127))
    )
    if len(source_offset) == 3:
        stagehand.audioSourceOffset = source_offset

    _clear_collection(stagehand.tags)
    for tag_value in asset_data.get("tags", []):
        tag_item = stagehand.tags.add()
        tag_item.value = str(tag_value)

    _clear_collection(stagehand.links)
    for link_index, link_data in enumerate(asset_data.get("links", [])):
        z_scale = float(obj.get("stagehand_recipe_link_z_scale", 1.0))
        if z_scale != 1.0:
            link_data = dict(link_data)
            pos_dir = list(link_data["posdir"])
            pos_dir[2] *= z_scale
            link_data["posdir"] = pos_dir
        link_item = stagehand.links.add()
        preserved_state = None
        if preserve_links:
            preserved_state = _pop_preserved_link_state(
                preserved_link_states,
                link_data,
                link_index,
            )
        _apply_stagehand_link_data(link_item, link_data, preserved_state=preserved_state)

    extra_indices = []
    for state in preserved_recipe_links:
        extra_indices.append(len(stagehand.links))
        link_item = stagehand.links.add()
        for name, value in state.items():
            if name != "index":
                setattr(link_item, name, value)
        ensure_stagehand_link_uid(link_item)
    if extra_indices:
        obj[RECIPE_EXTRA_LINKS_KEY] = extra_indices


def apply_stagehand_catalogue_data(obj, asset_data=None, preserve_links=False):
    global _audio_multi_edit_suppression

    _audio_multi_edit_suppression += 1
    try:
        return _apply_stagehand_catalogue_data(
            obj,
            asset_data=asset_data,
            preserve_links=preserve_links,
        )
    finally:
        _audio_multi_edit_suppression -= 1


def prevent_stagehand_edit_mode():
    obj = bpy.context.object
    if obj is None:
        return 0.2

    if getattr(obj, "stagehand", None) and obj.stagehand.is_stagehand_object and obj.mode == 'EDIT':
        try:
            bpy.ops.object.mode_set(mode='OBJECT')
        except RuntimeError:
            pass

    return 0.2


def _selected_stagehand_objects(context):
    return [
        obj
        for obj in context.selected_objects
        if getattr(obj, "stagehand", None) is not None and obj.stagehand.is_stagehand_object
    ]


def draw_audio_parameters(layout, stagehand):
    layout.prop(stagehand, "audioSplAtOneMeter")
    layout.prop(stagehand, "audioAttenuation")
    layout.prop(stagehand, "audioDelayMeters")
    layout.prop(stagehand, "audioHighpass")
    layout.prop(stagehand, "audioLowpass")
    layout.prop(stagehand, "audioReversePolarity")
    layout.prop(stagehand, "audioOmnidirectional")
    if not stagehand.audioOmnidirectional:
        layout.prop(stagehand, "audioHorizontalDispersion")
        layout.prop(stagehand, "audioVerticalDispersion")
        layout.prop(stagehand, "audioNearDispersionDistance")
        layout.prop(stagehand, "audioDispersionPlaneSize")
    layout.prop(stagehand, "audioSourceOffset")


class STAGEHAND_OT_add_object(bpy.types.Operator):
    bl_idname = "mesh.stagehand_add_object"
    bl_label = "Add Stagehand Object"
    bl_description = "Create a cube with Stagehand properties"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        bpy.ops.mesh.primitive_cube_add(location=context.scene.cursor.location)
        obj = context.active_object

        if obj is None:
            return {'CANCELLED'}

        obj.name = "Stagehand Object"
        apply_stagehand_catalogue_data(obj)
        return {'FINISHED'}


class STAGEHAND_OT_scale_guard(bpy.types.Operator):
    bl_idname = "stagehand.scale_guard"
    bl_label = "Stagehand Scale Guard"
    bl_description = "Prevent scaling Stagehand objects"

    def invoke(self, context, event):
        del event

        if _selected_stagehand_objects(context):
            self.report({'WARNING'}, "Scaling is disabled for Stagehand objects")
            return {'FINISHED'}

        return bpy.ops.transform.resize('INVOKE_DEFAULT')


class STAGEHAND_PT_object_properties(bpy.types.Panel):
    bl_label = "Stagehand"
    bl_idname = "STAGEHAND_PT_object_properties"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "object"

    @classmethod
    def poll(cls, context):
        obj = context.object
        return obj is not None and obj.stagehand.is_stagehand_object

    def draw(self, context):
        layout = self.layout
        stagehand = context.object.stagehand
        from . import Connections
        readonly_column = layout.column()
        readonly_column.enabled = False

        if stagehand.asset_id != 0:
            readonly_column.label(text=f"Asset ID: {stagehand.asset_id}")

        if stagehand.uid:
            readonly_column.label(text=f"UID: {stagehand.uid}")

        if stagehand.catalogueName:
            readonly_column.prop(stagehand, "catalogueName")

        readonly_column.prop(stagehand, "watt")

        if stagehand.tags:
            tags_box = readonly_column.box()
            tags_box.label(text="Tags")
            for tag_item in stagehand.tags:
                tags_box.label(text=tag_item.value)

        if stagehand.links:
            links_box = readonly_column.box()
            links_box.label(text=f"Links: {len(stagehand.links)}")
            for index, link_item in enumerate(stagehand.links, start=1):
                item_box = links_box.box()
                item_box.label(text=f"Link {index}")
                item_box.label(text=f"Type: {link_type_label(link_item.type)}")
                compatible_types = get_compatible_link_types(link_item.type)
                compatible_label = ", ".join(link_type_label(link_type) for link_type in compatible_types)
                item_box.label(text=f"Compatible With: {compatible_label or 'None'}")
                if link_item.uid:
                    item_box.label(text=f"Link UID: {link_item.uid}")
                item_box.prop(link_item, "type")
                item_box.prop(link_item, "allowRotations")
                item_box.prop(link_item, "cylindricalType")
                item_box.prop(link_item, "planeType")
                item_box.prop(link_item, "displayRadius")
                item_box.prop(link_item, "length")
                item_box.prop(link_item, "width")
                item_box.prop(link_item, "anchorForCables")
                item_box.prop(link_item, "posDir")
                connected_link_uid = Connections.get_connected_link_uid(link_item)
                if connected_link_uid:
                    connected_object_uid = Connections.get_link_parent_object_uid(connected_link_uid)
                    item_box.label(text=f"Connected UID: {connected_object_uid}")
                    item_box.label(text=f"Connected Link UID: {connected_link_uid}")

        if _stagehand_has_tag(stagehand, AUDIO_SOURCE_TAG):
            audio_box = layout.box()
            audio_box.label(text="Audio Source")
            selected_audio_count = len(_selected_audio_source_objects(context))
            if selected_audio_count > 1:
                audio_box.label(
                    text=f"Editing {selected_audio_count} selected sources",
                    icon='INFO',
                )
            audio_box.prop(stagehand, "audioMuted")
            audio_box.prop(stagehand, "audioSolo")
            draw_audio_parameters(audio_box, stagehand)


classes = (
    StagehandTagItem,
    StagehandLinkItem,
    StagehandObject,
    STAGEHAND_OT_add_object,
    STAGEHAND_OT_scale_guard,
    STAGEHAND_PT_object_properties,
)


def register_keymap():
    wm = bpy.context.window_manager
    kc = wm.keyconfigs.addon
    if not kc:
        return

    km = kc.keymaps.new(name='Object Mode', space_type='EMPTY')
    kmi = km.keymap_items.new(
        STAGEHAND_OT_scale_guard.bl_idname,
        type='S',
        value='PRESS',
    )
    addon_keymaps.append((km, kmi))


def unregister_keymap():
    safe_remove_keymaps(addon_keymaps)


def register():
    for cls in classes:
        safe_register_class(cls)

    safe_define_property(
        bpy.types.Object,
        "stagehand",
        bpy.props.PointerProperty(type=StagehandObject),
    )
    register_keymap()
    if not bpy.app.timers.is_registered(prevent_stagehand_edit_mode):
        bpy.app.timers.register(prevent_stagehand_edit_mode, first_interval=0.2)


def unregister():
    if bpy.app.timers.is_registered(prevent_stagehand_edit_mode):
        bpy.app.timers.unregister(prevent_stagehand_edit_mode)

    unregister_keymap()
    safe_remove_property(bpy.types.Object, "stagehand")

    for cls in reversed(classes):
        safe_unregister_class(cls)
