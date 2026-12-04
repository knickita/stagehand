from enum import IntEnum
from math import floor
from typing import NamedTuple


class LinkRotationConstraint(NamedTuple):
    axis: str
    min_degrees: float
    max_degrees: float
    step_degrees: float


class StagehandLinkType(IntEnum):
    LITEC30 = 0
    HOOK = 1
    PIPE = 2
    POWER_IN_CEE16A_MONO = 3
    POWER_OUT_CEE16A_MONO = 4
    POWER_IN_POWERCON_BLUE = 5
    POWER_OUT_POWERCON_BLUE = 6
    POWER_IN_POWERCON_WHITE = 7
    POWER_OUT_POWERCON_WHITE = 8
    POWER_IN_POWERCONTRUE = 9
    POWER_OUT_POWERCONTRUE = 10
    POWER_IN_CEE63A_PENTA = 11
    POWER_OUT_CEE63A_PENTA = 12
    LAYHER_ROSETTA = 13
    LAYHER_HOOK = 14
    LAYHER_UP = 15
    LAYHER_DOWN = 16
    YESTECH_MECHANICAL_LEFT = 17
    YESTECH_MECHANICAL_RIGHT = 18
    YESTECH_MECHANICAL_UP = 19
    YESTECH_MECHANICAL_DOWN = 20
    INFILED_MECHANICAL_LEFT = 21
    INFILED_MECHANICAL_RIGHT = 22
    INFILED_MECHANICAL_UP = 23
    INFILED_MECHANICAL_DOWN = 24
    LITEC40 = 25
    #non stiamo usando il numero 27, forse possiamo riutilizzarlo per altro?
    LITEC_CARRELLO_TRUSS = 26
    LITEC_CARRELLO_SECTION_INNER = 28
    SIXTEMA_JOINT = 29
    SIXTEMA_LEG_SITE = 30
    SIXTEMA_LEG = 31
    PLANE = 32
    POWER_IN_CEE32A_PENTA = 33
    POWER_OUT_CEE32A_PENTA = 34
    SELVOLINE_SEDE_TRAVETTA = 35
    SELVOLINE_TRAVETTA = 36
    SELVOLINE_SEDE_CAVALLA = 37
    SELVOLINE_CAVALLA = 38
    SELVOLINE_SEDE_TAVOLA = 39
    SELVOLINE_TAVOLA = 40
    SELVOLINE_MONTANTE = 41
    SELVOLINE_SEDE_MANCORRENTE = 42
    SELVOLINE_MANCORRENTE = 43
    SELVOLINE_SEDE_DIAGONALE = 46
    SELVOLINE_DIAGONALE = 47
    VIO_208_UP = 48
    VIO_208_DOWN = 49
    LITECPIPE = 50
    LAYHER_GRATTUGIA_F = 51
    LAYHER_GRATTUGIA_M = 52


LINK_COMPATIBILITY = {
    StagehandLinkType.LITEC30: (
        StagehandLinkType.LITEC30,
        StagehandLinkType.LITEC_CARRELLO_TRUSS,
    ),
    StagehandLinkType.HOOK: (StagehandLinkType.PIPE,),
    StagehandLinkType.PIPE: (
        StagehandLinkType.HOOK,
        StagehandLinkType.LITEC_CARRELLO_SECTION_INNER,
    ),
    StagehandLinkType.POWER_IN_CEE16A_MONO: (StagehandLinkType.POWER_OUT_CEE16A_MONO,),
    StagehandLinkType.POWER_OUT_CEE16A_MONO: (StagehandLinkType.POWER_IN_CEE16A_MONO,),
    StagehandLinkType.POWER_IN_POWERCON_BLUE: (StagehandLinkType.POWER_OUT_POWERCON_BLUE,),
    StagehandLinkType.POWER_OUT_POWERCON_BLUE: (StagehandLinkType.POWER_IN_POWERCON_BLUE,),
    StagehandLinkType.POWER_IN_POWERCON_WHITE: (StagehandLinkType.POWER_OUT_POWERCON_WHITE,),
    StagehandLinkType.POWER_OUT_POWERCON_WHITE: (StagehandLinkType.POWER_IN_POWERCON_WHITE,),
    StagehandLinkType.POWER_IN_POWERCONTRUE: (StagehandLinkType.POWER_OUT_POWERCONTRUE,),
    StagehandLinkType.POWER_OUT_POWERCONTRUE: (StagehandLinkType.POWER_IN_POWERCONTRUE,),
    StagehandLinkType.POWER_IN_CEE63A_PENTA: (StagehandLinkType.POWER_OUT_CEE63A_PENTA,),
    StagehandLinkType.POWER_OUT_CEE63A_PENTA: (StagehandLinkType.POWER_IN_CEE63A_PENTA,),
    StagehandLinkType.POWER_IN_CEE32A_PENTA: (StagehandLinkType.POWER_OUT_CEE32A_PENTA,),
    StagehandLinkType.POWER_OUT_CEE32A_PENTA: (StagehandLinkType.POWER_IN_CEE32A_PENTA,),
    StagehandLinkType.LAYHER_ROSETTA: (StagehandLinkType.LAYHER_HOOK,),
    StagehandLinkType.LAYHER_HOOK: (StagehandLinkType.LAYHER_ROSETTA,),
    StagehandLinkType.LAYHER_UP: (StagehandLinkType.LAYHER_DOWN,),
    StagehandLinkType.LAYHER_DOWN: (StagehandLinkType.LAYHER_UP,),
    StagehandLinkType.YESTECH_MECHANICAL_LEFT: (StagehandLinkType.YESTECH_MECHANICAL_RIGHT,),
    StagehandLinkType.YESTECH_MECHANICAL_RIGHT: (StagehandLinkType.YESTECH_MECHANICAL_LEFT,),
    StagehandLinkType.YESTECH_MECHANICAL_UP: (StagehandLinkType.YESTECH_MECHANICAL_DOWN,),
    StagehandLinkType.YESTECH_MECHANICAL_DOWN: (StagehandLinkType.YESTECH_MECHANICAL_UP,),
    StagehandLinkType.INFILED_MECHANICAL_LEFT: (StagehandLinkType.INFILED_MECHANICAL_RIGHT,),
    StagehandLinkType.INFILED_MECHANICAL_RIGHT: (StagehandLinkType.INFILED_MECHANICAL_LEFT,),
    StagehandLinkType.INFILED_MECHANICAL_UP: (StagehandLinkType.INFILED_MECHANICAL_DOWN,),
    StagehandLinkType.INFILED_MECHANICAL_DOWN: (StagehandLinkType.INFILED_MECHANICAL_UP,),
    StagehandLinkType.LITEC40: (
        StagehandLinkType.LITEC40,
        StagehandLinkType.LITEC_CARRELLO_TRUSS,
    ),
    StagehandLinkType.LITEC_CARRELLO_TRUSS: (
        StagehandLinkType.LITEC30,
        StagehandLinkType.LITEC40,
    ),
    StagehandLinkType.LITEC_CARRELLO_SECTION_INNER: (StagehandLinkType.PIPE,),
    StagehandLinkType.SIXTEMA_JOINT: (StagehandLinkType.SIXTEMA_JOINT,),
    StagehandLinkType.SIXTEMA_LEG_SITE: (StagehandLinkType.SIXTEMA_LEG,),
    StagehandLinkType.SIXTEMA_LEG: (StagehandLinkType.SIXTEMA_LEG_SITE,),
    StagehandLinkType.SELVOLINE_SEDE_TRAVETTA: (
        StagehandLinkType.SELVOLINE_TRAVETTA,
        StagehandLinkType.SELVOLINE_MONTANTE,
    ),
    StagehandLinkType.SELVOLINE_TRAVETTA: (StagehandLinkType.SELVOLINE_SEDE_TRAVETTA,),
    StagehandLinkType.SELVOLINE_SEDE_CAVALLA: (StagehandLinkType.SELVOLINE_CAVALLA,),
    StagehandLinkType.SELVOLINE_CAVALLA: (StagehandLinkType.SELVOLINE_SEDE_CAVALLA,),
    StagehandLinkType.SELVOLINE_SEDE_TAVOLA: (StagehandLinkType.SELVOLINE_TAVOLA,),
    StagehandLinkType.SELVOLINE_TAVOLA: (StagehandLinkType.SELVOLINE_SEDE_TAVOLA,),
    StagehandLinkType.SELVOLINE_MONTANTE: (StagehandLinkType.SELVOLINE_SEDE_TRAVETTA,),
    StagehandLinkType.SELVOLINE_SEDE_MANCORRENTE: (StagehandLinkType.SELVOLINE_MANCORRENTE,),
    StagehandLinkType.SELVOLINE_MANCORRENTE: (StagehandLinkType.SELVOLINE_SEDE_MANCORRENTE,),
    StagehandLinkType.SELVOLINE_SEDE_DIAGONALE: (StagehandLinkType.SELVOLINE_DIAGONALE,),
    StagehandLinkType.SELVOLINE_DIAGONALE: (StagehandLinkType.SELVOLINE_SEDE_DIAGONALE,),
    StagehandLinkType.VIO_208_UP: (StagehandLinkType.VIO_208_DOWN,),
    StagehandLinkType.VIO_208_DOWN: (StagehandLinkType.VIO_208_UP,),
    StagehandLinkType.LITECPIPE: (StagehandLinkType.LITECPIPE,),
    StagehandLinkType.LAYHER_GRATTUGIA_F: (StagehandLinkType.LAYHER_GRATTUGIA_M,),
    StagehandLinkType.LAYHER_GRATTUGIA_M: (StagehandLinkType.LAYHER_GRATTUGIA_F,),
}


# The key order is (parent/outgoing link type, child/incoming link type).
# Add future cabinet/link families here without changing transform logic.
CHILD_LINK_ROTATION_CONSTRAINTS = {
    (
        StagehandLinkType.VIO_208_DOWN,
        StagehandLinkType.VIO_208_UP,
    ): LinkRotationConstraint(
        axis="X",
        min_degrees=0.0,
        max_degrees=10.0,
        step_degrees=1.0,
    ),
}


# Power sockets follow the POWER_IN_/POWER_OUT_ naming convention.
POWER_INPUT_LINK_TYPES = {
    link_type
    for link_type in StagehandLinkType
    if link_type.name.startswith("POWER_IN_")
}
THREEPHASE_POWER_INPUT_LINK_TYPES = {
    link_type
    for link_type in POWER_INPUT_LINK_TYPES
    if link_type.name.endswith("_PENTA")
}
MONOPHASE_POWER_INPUT_LINK_TYPES = POWER_INPUT_LINK_TYPES - THREEPHASE_POWER_INPUT_LINK_TYPES


def _compatible_link_types_for(link_types):
    return {
        compatible_type
        for link_type in link_types
        for compatible_type in LINK_COMPATIBILITY.get(link_type, set())
    }


MONOPHASE_POWER_OUTPUT_LINK_TYPES = _compatible_link_types_for(
    MONOPHASE_POWER_INPUT_LINK_TYPES
)
THREEPHASE_POWER_OUTPUT_LINK_TYPES = _compatible_link_types_for(
    THREEPHASE_POWER_INPUT_LINK_TYPES
)


THREEPHASE_POWER_LINK_TYPES = {
    *THREEPHASE_POWER_INPUT_LINK_TYPES,
    *THREEPHASE_POWER_OUTPUT_LINK_TYPES,
}


POWER_OUTPUT_LINK_TYPES = MONOPHASE_POWER_OUTPUT_LINK_TYPES | THREEPHASE_POWER_OUTPUT_LINK_TYPES
POWER_LINK_TYPES = POWER_INPUT_LINK_TYPES | POWER_OUTPUT_LINK_TYPES


QUARTER_TURN_ROTATION_LINK_TYPES = {
    StagehandLinkType.LITEC30,
    StagehandLinkType.LAYHER_UP,
    StagehandLinkType.LAYHER_DOWN,
    StagehandLinkType.LITEC40,
    StagehandLinkType.SIXTEMA_LEG_SITE,
    StagehandLinkType.SIXTEMA_LEG,
}


def coerce_link_type(value):
    if isinstance(value, StagehandLinkType):
        return value

    return StagehandLinkType(int(value))


def get_child_link_rotation_constraint(parent_link_type, child_link_type):
    """Return the allowed local hinge rotation for a parent/child link pair."""
    key = (
        coerce_link_type(parent_link_type),
        coerce_link_type(child_link_type),
    )
    return CHILD_LINK_ROTATION_CONSTRAINTS.get(key)


def snap_child_link_rotation_degrees(
    parent_link_type,
    child_link_type,
    angle_degrees,
):
    """Clamp and snap a configured child-link angle, or return None."""
    constraint = get_child_link_rotation_constraint(
        parent_link_type,
        child_link_type,
    )
    if constraint is None:
        return None

    clamped = min(
        constraint.max_degrees,
        max(constraint.min_degrees, float(angle_degrees)),
    )
    step_index = floor(
        ((clamped - constraint.min_degrees) / constraint.step_degrees) + 0.5
    )
    snapped = constraint.min_degrees + (step_index * constraint.step_degrees)
    return min(constraint.max_degrees, max(constraint.min_degrees, snapped))


def get_compatible_link_types(link_type):
    link_type = coerce_link_type(link_type)
    return LINK_COMPATIBILITY.get(link_type, ())


def are_link_types_compatible(source_link_type, target_link_type):
    source_link_type = coerce_link_type(source_link_type)
    target_link_type = coerce_link_type(target_link_type)
    return target_link_type in get_compatible_link_types(source_link_type)


def is_monophase_power_input(link_type):
    return coerce_link_type(link_type) in MONOPHASE_POWER_INPUT_LINK_TYPES


def is_any_power_input(link_type):
    return coerce_link_type(link_type) in POWER_INPUT_LINK_TYPES


def is_threephase_power_link(link_type):
    return coerce_link_type(link_type) in THREEPHASE_POWER_LINK_TYPES


def default_link_allow_rotations(link_type):
    link_type = coerce_link_type(link_type)
    if link_type == StagehandLinkType.LITECPIPE:
        return "free"
    if link_type in QUARTER_TURN_ROTATION_LINK_TYPES:
        return "90"

    return "none"


def visualize_in_editor(link):
    link_type = getattr(link, "type", link)
    return coerce_link_type(link_type) != StagehandLinkType.PLANE


def link_type_label(link_type):
    link_type = coerce_link_type(link_type)
    return link_type.name.replace("_", " ").title()
