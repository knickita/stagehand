bl_info = {
    "name": "Stagehand",
    "author": "Nick",
    "version": (0, 0, 8),
    "blender": (3, 0, 0)
}

import importlib
import sys

# pylint: disable=fixme, import-error


def _load_submodule(module_name):
    qualified_name = f"{__name__}.{module_name}"
    existing_module = sys.modules.get(qualified_name)
    if existing_module is not None:
        return importlib.reload(existing_module)
    return importlib.import_module(f".{module_name}", __name__)


AddStagehandObject = _load_submodule("AddStagehandObject")
ProjectDatabase = _load_submodule("ProjectDatabase")
Connections = _load_submodule("Connections")
FirstPersonLook = _load_submodule("FirstPersonLook")
LinkMode = _load_submodule("LinkMode")
LoadCatalogue = _load_submodule("LoadCatalogue")
Recipes = _load_submodule("Recipes")
StagehandControls = _load_submodule("StagehandControls")
AudioVisualization = _load_submodule("AudioVisualization")
AudioManagement = _load_submodule("AudioManagement")
MenuConfiguration = _load_submodule("MenuConfiguration")
MvrImport = _load_submodule("MvrImport")
Alerts = _load_submodule("Alerts")
UpdateAddon = _load_submodule("UpdateAddon")
OptionsPanel = _load_submodule("OptionsPanel")
PdfDrawings = _load_submodule("PdfDrawings")
PowerManagement = _load_submodule("PowerManagement")
PowerPdf = _load_submodule("PowerPdf")
RentmanExport = _load_submodule("RentmanExport")
SnapLogics = _load_submodule("SnapLogics")
StageGeometry = _load_submodule("StageGeometry")
StageLighting = _load_submodule("StageLighting")
StageVolume = _load_submodule("StageVolume")
StageEngine = _load_submodule("StageEngine")

classes = (    
    StageEngine,
    AddStagehandObject,
    ProjectDatabase,
    Connections,
    FirstPersonLook,
    LinkMode,
    LoadCatalogue,
    Recipes,
    StagehandControls,
    AudioVisualization,
    AudioManagement,
    MvrImport,
    PdfDrawings,
    PowerManagement,
    PowerPdf,
    RentmanExport,
    MenuConfiguration,
    Alerts,
    UpdateAddon,
    OptionsPanel,
    SnapLogics,
)


def register():
    registered_modules = []
    try:
        for cls in classes:
            cls.register()
            registered_modules.append(cls)
    except Exception:
        for cls in reversed(registered_modules):
            try:
                cls.unregister()
            except Exception:
                continue
        raise


def unregister():
    for cls in reversed(classes):
        try:
            cls.unregister()
        except Exception as x:
            print(x)
            continue


if __name__ == "__main__":
    register()
