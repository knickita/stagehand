import importlib
import sys


def _load_submodule(module_name):
    qualified_name = f"{__name__}.{module_name}"
    existing_module = sys.modules.get(qualified_name)
    if existing_module is not None:
        return importlib.reload(existing_module)
    return importlib.import_module(f".{module_name}", __name__)


solver = _load_submodule("solver")
phase_patch = _load_submodule("phase_patch")
scene = _load_submodule("scene")
mesh = _load_submodule("mesh")
editor = _load_submodule("editor")
hover = _load_submodule("hover")
operators = _load_submodule("operators")


def register():
    operators.register()
    try:
        editor.register()
    except Exception:
        operators.unregister()
        raise
    try:
        hover.register()
    except Exception:
        hover.unregister()
        editor.unregister()
        operators.unregister()
        raise


def unregister():
    hover.unregister()
    editor.unregister()
    operators.unregister()
