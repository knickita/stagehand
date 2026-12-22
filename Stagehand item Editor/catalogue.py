"""Dati Stagehand, senza dipendenze da Blender o da Qt."""
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import tempfile

ADDON = Path(__file__).resolve().parents[1] / "Stagehand"
DEFAULT_FILE = ADDON / "Catalogue.json"


def model_path(folder, mesh):
    path = folder / mesh
    if not mesh.strip() or not path.name:
        return None
    if "\x00" in mesh:
        return None
    if path.suffix.lower() in (".glb", ".gltf"):
        return path if path.is_file() else None
    for ext in (".glb", ".gltf"):
        candidate = path.with_suffix(ext)
        if candidate.is_file():
            return candidate
    return None


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def check_link(link, label):
    if not isinstance(link, dict) or type(link.get("type")) is not int:
        raise ValueError(f"{label} · tipo di link non valido.")
    pose = link.get("posdir")
    if not isinstance(pose, list) or len(pose) != 7 or not all(map(number, pose)):
        raise ValueError(f"{label} · posdir richiede 7 numeri.")
    if math.hypot(*pose[3:]) < 1e-10:
        raise ValueError(f"{label} · rotazione nulla. Imposta W a 1 per la rotazione identità.")
    for key in ("displayradius", "length", "width"):
        if key in link and (not number(link[key]) or link[key] < 0):
            raise ValueError(f"{label} · {key} non valido.")
    if "phase" in link and (type(link["phase"]) is not int or link["phase"] not in (0, 1, 2, 3)):
        raise ValueError(f"{label} · fase non valida.")


def check_unique_ids(data):
    occurrences = {}
    for group, label, sign in (("items", "Item", 1), ("variants", "Variante", -1)):
        for position, entry in enumerate(data.get(group, []), start=1):
            if not isinstance(entry, dict):
                raise ValueError(f"{label} {position} non è un oggetto.")
            uid = entry.get("uniqueId")
            if type(uid) is not int or uid * sign <= 0:
                raise ValueError(f"{label} {position} · uniqueId non valido ({uid}).")
            name = entry.get("name")
            title = f"{label} {position}" + (f" «{name}»" if name else "")
            occurrences.setdefault(uid, []).append(title)

    conflicts = [
        f"ID {uid} — " + ", ".join(entries)
        for uid, entries in occurrences.items() if len(entries) > 1
    ]
    if conflicts:
        raise ValueError("Ogni ID deve essere univoco. ID duplicati nel catalogo\n\n"
                         + "\n".join(conflicts))


def validate(data, *, saving=False):
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError("Il catalogo deve contenere una lista «items».")
    if not isinstance(data.get("variants", []), list):
        raise ValueError("«variants» deve essere una lista.")
    check_unique_ids(data)
    by_id = {item["uniqueId"]: item for item in data["items"]}
    for group in ("items", "variants"):
        for entry in data.get(group, []):
            uid = entry["uniqueId"]
            if not isinstance(entry.get("links", []), list):
                raise ValueError(f"#{uid} · links deve essere una lista.")
            if group == "items":
                for key in ("name", "mesh3d"):
                    value = entry.get(key, "")
                    if not isinstance(value, str) or (saving and not value.strip()):
                        raise ValueError(f"#{uid} · specifica il campo {key}.")
                tags = entry.get("tags", [])
                if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
                    raise ValueError(f"#{uid} · tag non validi.")
                if "watt" in entry and not number(entry["watt"]):
                    raise ValueError(f"#{uid} · potenza non valida.")
                for i, link in enumerate(entry.get("links", [])):
                    check_link(link, f"#{uid} · link {i}")
            else:
                parent = entry.get("parentId")
                if type(parent) is not int or parent <= 0 or parent not in by_id:
                    raise ValueError(f"Variante #{uid} · item di origine inesistente.")
                links = by_id[parent].get("links", [])
                seen = set()
                for override in entry.get("links", []):
                    i = override.get("parentId") if isinstance(override, dict) else None
                    if type(i) is not int or not 0 <= i < len(links) or i in seen:
                        raise ValueError(f"Variante #{uid} · parentId di link non valido ({i}).")
                    check_link(links[i] | override, f"Variante #{uid} · link {i}")
                    seen.add(i)
    json.dumps(data, allow_nan=False)


def read_catalogue(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    validate(data)
    return data


def write_catalogue(path, data):
    """Sostituzione atomica solo dopo la validazione e la scrittura completa."""
    validate(data, saving=True)
    text = json.dumps(data, indent=4, ensure_ascii=False, allow_nan=False) + "\n"
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        temp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def add_item(data, source=None):
    uid = max((i["uniqueId"] for i in data["items"]), default=0) + 1
    if source is None:
        item = dict(name="Nuovo item", uniqueId=uid, mesh3d="", tags=[], links=[])
    else:
        item = deepcopy(source)
        item.update(uniqueId=uid, name=source["name"] + " (copia)")
    data["items"].append(item)
    return item


def remove_link(data, item, index):
    # Le varianti referenziano gli indici dei link, non il loro tipo.
    item["links"].pop(index)
    for variant in data.get("variants", []):
        if variant["parentId"] == item["uniqueId"] and "links" in variant:
            overrides = variant["links"]
            overrides[:] = [o for o in overrides if o["parentId"] != index]
            for override in overrides:
                if override["parentId"] > index:
                    override["parentId"] -= 1
