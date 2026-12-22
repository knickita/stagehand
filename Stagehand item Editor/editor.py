"""Editor desktop del catalogo Stagehand."""
from copy import deepcopy
import json
from pathlib import Path
import sys

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QMessageBox, QPlainTextEdit, QScrollArea, QSplitter, QVBoxLayout, QWidget,
)

from catalogue import (ADDON, DEFAULT_FILE, add_item, model_path, read_catalogue,
                       remove_link, write_catalogue)
from links import LinkForm, Number, button, marker, rotate_axis, row

HERE = Path(__file__).resolve().parent
ITEM_KEYS = {"name", "uniqueId", "mesh3d", "tags", "links", "watt"}


def heading(text):
    label = QLabel(text)
    label.setObjectName("section")
    return label


def panel():
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(14, 14, 14, 14)
    layout.setSpacing(9)
    return widget, layout


class Editor(QMainWindow):
    def __init__(self, path=DEFAULT_FILE):
        super().__init__()
        self.resize(1340, 850)
        self.path = None
        self.data = {"items": []}
        self.item = None
        self.new_ids = set()
        self.gesture = None
        self.dirty = False
        self.loading = False

        body = QWidget()
        self.setCentralWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        bar = QWidget()
        bar.setObjectName("bar")
        tools = QHBoxLayout(bar)
        tools.setContentsMargins(16, 10, 16, 10)
        tools.addWidget(heading("STAGEHAND   /   ITEM EDITOR"))
        tools.addStretch()
        self.state = QLabel()
        tools.addWidget(self.state)
        for label, fn, shortcut in [
            ("Apri…", self.open_file, "Ctrl+O"),
            ("Salva con nome…", lambda: self.save(True), "Ctrl+Shift+S"),
            ("Salva", self.save, "Ctrl+S"),
        ]:
            btn = button(label, fn)
            if label == "Salva":
                btn.setObjectName("primary")
            btn.setToolTip(shortcut)
            QShortcut(QKeySequence(shortcut), self, activated=fn)
            tools.addWidget(btn)
        layout.addWidget(bar)
        split = QSplitter()
        split.setChildrenCollapsible(False)
        layout.addWidget(split, 1)
        library, left = panel()
        library.setMinimumWidth(204)
        self.count = heading("")
        left.addWidget(self.count)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Cerca nome, ID o tag")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_items)
        left.addWidget(self.search)
        self.items = QListWidget()
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.items.currentRowChanged.connect(self.select_item)
        left.addWidget(self.items, 1)
        self.copy_btn = button("Duplica", lambda: self.new_item(True))
        new_btn = button("+ Nuovo", self.new_item)
        new_btn.setObjectName("primary")
        left.addLayout(row(new_btn, self.copy_btn))
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.new_item)
        split.addWidget(library)

        middle = QWidget()
        center = QVBoxLayout(middle)
        center.setContentsMargins(0, 10, 0, 10)
        self.preview = QQuickWidget()
        self.preview.setResizeMode(QQuickWidget.SizeRootObjectToView)
        self.preview.setSource(QUrl.fromLocalFile(str(HERE / "Viewport.qml")))
        self.scene = self.preview.rootObject()
        if self.scene is None:
            raise RuntimeError("\n".join(e.toString() for e in self.preview.errors()))
        controls = QHBoxLayout()
        controls.setContentsMargins(12, 0, 12, 2)
        for name, key in [("Link", "showLinks"), ("Griglia", "showGrid"), ("Studio", "studio")]:
            check = QCheckBox(name)
            check.setChecked(True)
            check.toggled.connect(lambda on, k=key: self.scene.setProperty(k, on))
            controls.addWidget(check)
        controls.addStretch()
        self.transform_tools = QButtonGroup(self)
        for mode, title in enumerate(("Vista", "Sposta", "Ruota")):
            btn = button(title, lambda m=mode: self.scene.setProperty("tool", m))
            self.transform_tools.addButton(btn, mode)
            btn.setCheckable(True)
            btn.setChecked(mode == 1)
            controls.addWidget(btn)
        controls.addWidget(button("Inquadra   F", self.scene.fit))
        QShortcut(QKeySequence("F"), self.preview, activated=self.scene.fit,
                  context=Qt.WidgetShortcut)
        self.preview.setFocusPolicy(Qt.StrongFocus)
        center.addLayout(controls)
        center.addWidget(self.preview, 1)
        help_label = QLabel("Trascina le frecce o gli anelli  ·  Esc annulla  ·  Maiusc + clic posiziona\n"
                            "Centrale per orbitare  ·  Maiusc + centrale per spostare  ·  Rotella per zoom")
        help_label.setObjectName("help")
        help_label.setAlignment(Qt.AlignCenter)
        help_label.setWordWrap(True)
        center.addWidget(help_label)
        split.addWidget(middle)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(376)
        self.inspector, right = panel()
        scroll.setWidget(self.inspector)
        split.addWidget(scroll)
        split.setSizes([255, 685, 400])
        split.setStretchFactor(1, 1)
        self.item_title = heading("")
        self.discard_btn = button("Scarta nuovo item", self.discard_new)
        right.addLayout(row(self.item_title, self.discard_btn))
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.name = QLineEdit()
        self.mesh = QLineEdit()
        self.tags = QLineEdit()
        self.tags.setPlaceholderText("Tag separati da virgole")
        self.mesh.setPlaceholderText("Models/…")
        self.watt = Number(-1, 1, 3)
        self.watt.setSpecialValueText("—")
        self.watt.setSuffix("  W")
        self.watt.setToolTip("Imposta -1 per omettere il campo watt.")
        form.addRow("Nome", self.name)
        form.addRow("Modello", row(self.mesh, button("Sfoglia…", self.browse)))
        form.addRow("Tag", self.tags)
        form.addRow("Potenza", row(self.watt, button("Altri campi…", self.extra)))
        self.name.textEdited.connect(lambda v: self.set_field("name", v))
        self.tags.textEdited.connect(lambda v: self.set_field(
            "tags", [t.strip() for t in v.split(",") if t.strip()]))
        self.mesh.textEdited.connect(lambda v: self.set_field("mesh3d", v.strip()))
        self.mesh.editingFinished.connect(self.refresh_model)
        self.watt.valueChanged.connect(lambda v: self.set_field("watt", v if v >= 0 else None))
        right.addLayout(form)
        right.addSpacing(10)

        self.links = LinkForm()
        self.links.selected.connect(lambda i: self.scene.setProperty("selected", i))
        self.links.changed.connect(self.links_changed)
        self.links.add.connect(self.append_link)
        self.links.duplicate.connect(lambda: self.append_link(True))
        self.links.remove.connect(self.delete_link)
        self.scene.linkClicked.connect(self.links.selector.setCurrentIndex)
        self.scene.placed.connect(self.links.place)
        self.scene.dragStarted.connect(self.start_drag)
        self.scene.dragDelta.connect(self.update_drag)
        self.scene.dragFinished.connect(self.end_drag)
        right.addWidget(self.links)
        right.addStretch()
        self.load(path)

    @property
    def folder(self):
        return self.path.parent if self.path else ADDON

    def mark(self, dirty=True):
        self.dirty = dirty
        name = self.path.name if self.path else "Senza nome"
        self.setWindowTitle(f"{'* ' if dirty else ''}{name} — Stagehand Item Editor")
        self.state.setText("Modifiche da salvare   " if dirty else name + "   ")
        self.state.setToolTip(str(self.path or ""))

    def load(self, path):
        try:
            data = read_catalogue(path)
            stamp = path.stat().st_mtime_ns
        except (ValueError, OSError, OverflowError) as exc:
            QMessageBox.warning(self, "Impossibile aprire il catalogo", str(exc))
            if self.path is None:
                self.select_item(-1)
                self.mark(False)
            return
        self.search.clear()
        self.items.clear()
        self.new_ids.clear()
        self.data, self.path, self.stamp = data, path, stamp
        for item in data["items"]:
            self.items.addItem(QListWidgetItem())
            self.rename_row(self.items.count() - 1, item)
        self.filter_items()
        self.items.setCurrentRow(0)
        if not self.items.count():
            self.select_item(-1)
        self.mark(False)

    def open_file(self):
        if self.confirm_changes():
            filename, _ = QFileDialog.getOpenFileName(self, "Apri catalogo", str(self.folder),
                                                       "Cataloghi (*.json)")
            if filename:
                self.load(Path(filename))

    def save(self, save_as=False):
        self.scene.finishDrag(False)
        if self.focusWidget():
            self.focusWidget().clearFocus()
        target = self.path
        if save_as or not target:
            filename, _ = QFileDialog.getSaveFileName(
                self, "Salva catalogo", str(target or DEFAULT_FILE), "Cataloghi (*.json)")
            if not filename:
                return False
            target = Path(filename)
            if not target.suffix:
                target = target.with_suffix(".json")
        try:
            if target == self.path and target.exists() and target.stat().st_mtime_ns != self.stamp:
                if QMessageBox.question(self, "Catalogo cambiato",
                        "Il file è stato modificato da un altro programma. Sovrascriverlo?",
                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return False
            write_catalogue(target, self.data)
            self.path = target
            self.stamp = target.stat().st_mtime_ns
        except (OSError, ValueError, OverflowError) as exc:
            QMessageBox.warning(self, "Salvataggio non riuscito", str(exc))
            return False
        self.new_ids.clear()
        self.discard_btn.hide()
        self.mark(False)
        self.refresh_model()
        return True

    def confirm_changes(self):
        if not self.dirty:
            return True
        box = QMessageBox(QMessageBox.Question, "Modifiche in sospeso",
                          "Vuoi salvare le modifiche al catalogo?", parent=self)
        save = box.addButton("Salva", QMessageBox.AcceptRole)
        discard = box.addButton("Scarta", QMessageBox.DestructiveRole)
        box.addButton("Annulla", QMessageBox.RejectRole)
        box.setDefaultButton(save)
        box.exec()
        return box.clickedButton() == discard or (box.clickedButton() == save and self.save())

    def closeEvent(self, event):
        if not self.confirm_changes():
            event.ignore()
        else:
            event.accept()

    def rename_row(self, i, item):
        entry = self.items.item(i)
        label = f"{item['uniqueId']:02d}    {item.get('name', '')}"
        entry.setText(label)
        entry.setToolTip(label + "\n" + item.get("mesh3d", ""))

    def filter_items(self):
        query = self.search.text().casefold().split()
        count = 0
        for i in range(self.items.count()):
            entry = self.items.item(i)
            tags = self.data["items"][i].get("tags", [])
            text = " ".join([entry.text(), *tags]).casefold()
            match = all(word in text for word in query)
            entry.setHidden(not match)
            count += match
        self.count.setText(f"CATALOGO  ·  {count}")
        current = self.items.currentItem()
        if not current or current.isHidden():
            first = next((i for i in range(self.items.count())
                          if not self.items.item(i).isHidden()), -1)
            self.items.setCurrentRow(first)

    def select_item(self, index):
        self.item = self.data["items"][index] if index >= 0 else None
        self.discard_btn.setVisible(index >= 0 and self.item["uniqueId"] in self.new_ids)
        self.inspector.setEnabled(index >= 0)
        self.copy_btn.setEnabled(index >= 0)
        item = self.item or {}
        self.loading = True
        self.item_title.setText(f"ITEM   /   #{item.get('uniqueId', '—')}")
        self.name.setText(item.get("name", ""))
        self.mesh.setText(item.get("mesh3d", ""))
        self.mesh.setCursorPosition(0)
        self.tags.setText(", ".join(item.get("tags", [])))
        self.watt.setValue(item.get("watt", -1))
        self.loading = False
        self.links.bind(item.get("links", []))
        self.update_markers()
        self.refresh_model()

    def new_item(self, duplicate=False):
        self.search.clear()
        item = add_item(self.data, self.item if duplicate else None)
        self.new_ids.add(item["uniqueId"])
        self.items.addItem(QListWidgetItem())
        index = self.items.count() - 1
        self.rename_row(index, item)
        self.filter_items()
        self.items.setCurrentRow(index)
        self.name.setFocus()
        self.name.selectAll()
        self.mark()

    def discard_new(self):
        uid = self.item["uniqueId"]
        if uid not in self.new_ids:
            return
        if QMessageBox.question(self, "Scarta nuovo item", "Eliminare questa bozza?",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        index = self.items.currentRow()
        self.new_ids.remove(uid)
        self.items.blockSignals(True)
        self.data["items"].pop(index)
        self.items.takeItem(index)
        self.items.blockSignals(False)
        self.filter_items()
        self.select_item(self.items.currentRow())

    def set_field(self, key, value):
        if self.loading or self.item is None:
            return
        if value is None:
            self.item.pop(key, None)
        else:
            self.item[key] = value
        self.rename_row(self.items.currentRow(), self.item)
        self.mark()

    def extra(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Altri campi dell’item")
        dialog.resize(510, 480)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Proprietà aggiuntive in JSON, compresi i parametri audio."))
        extra = {k: v for k, v in self.item.items() if k not in ITEM_KEYS}
        editor = QPlainTextEdit(json.dumps(extra, ensure_ascii=False, indent=4))
        layout.addWidget(editor)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        while dialog.exec():
            try:
                fields = json.loads(editor.toPlainText())
                if not isinstance(fields, dict) or ITEM_KEYS.intersection(fields):
                    raise ValueError("Inserisci un oggetto JSON senza i campi del modulo principale.")
                if "audio" in fields and not isinstance(fields["audio"], dict):
                    raise ValueError("Il campo audio deve essere un oggetto.")
                json.dumps(fields, allow_nan=False)
            except ValueError as exc:
                QMessageBox.warning(self, "Campi non validi", str(exc))
                continue
            if fields != extra:
                for key in extra:
                    del self.item[key]
                self.item.update(fields)
                self.mark()
            break

    def resolve(self, mesh):
        return model_path(self.folder, mesh) or model_path(ADDON, mesh)

    def browse(self):
        base = self.folder if (self.folder / "Models").exists() else ADDON
        path, _ = QFileDialog.getOpenFileName(self, "Scegli modello", str(base / "Models"),
                                               "Modelli glTF (*.glb *.gltf)")
        if path:
            file = Path(path)
            if file.is_relative_to(base):
                file = file.relative_to(base)
            if file.suffix.lower() == ".glb" and "." not in file.stem:
                file = file.with_suffix("")
            self.mesh.setText(file.as_posix())
            self.set_field("mesh3d", self.mesh.text())
            self.refresh_model()

    def refresh_model(self):
        mesh = (self.item or {}).get("mesh3d", "")
        path = self.resolve(mesh)
        hint = ""
        if self.item is None:
            hint = "Apri un catalogo o crea un item"
        elif not mesh:
            hint = "Scegli un modello GLB o glTF con «Sfoglia»"
        elif not path:
            hint = f"Modello non trovato\n{mesh}"
        self.scene.setProperty("hint", hint)
        self.scene.setProperty("source", QUrl.fromLocalFile(str(path)) if path else QUrl())

    def start_drag(self, axis, rotating):
        if self.links.index >= 0:
            link = self.links.link
            self.gesture = (link, link["posdir"][:], axis, rotating, self.dirty)

    def update_drag(self, value):
        if self.gesture is None or self.links.index < 0:
            return
        link, start, axis, rotating, _ = self.gesture
        if self.links.link is not link:
            return
        pose = start[:]
        if rotating:
            pose[3:] = rotate_axis(start[3:], axis, value)
        else:
            pose[axis] += value
        self.links.apply_pose(pose)

    def end_drag(self, cancel):
        if self.gesture is None:
            return
        link, start, _, _, was_dirty = self.gesture
        self.gesture = None
        if self.links.index >= 0 and self.links.link is link:
            if cancel:
                self.links.apply_pose(start)
            if link["posdir"] == start:
                self.mark(was_dirty)

    def update_markers(self):
        self.scene.setProperty("markers", [marker(link) for link in self.links.links])

    def links_changed(self):
        self.update_markers()
        self.mark()

    def append_link(self, duplicate=False):
        links = self.item.setdefault("links", [])
        link = deepcopy(self.links.link) if duplicate else dict(
            posdir=[0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0], displayradius=0.05,
            type=0, allowrotations="90")
        links.append(link)
        self.links.bind(links, len(links)-1)
        self.links_changed()

    def delete_link(self):
        i = self.links.index
        message = (f"Rimuovere il link {i} da «{self.item['name']}»?\n\n"
                   "Gli indici successivi cambieranno. Le varianti del catalogo saranno "
                   "aggiornate e le personalizzazioni di questo link saranno eliminate. "
                   "Controlla i riferimenti in Recipes.json e nei progetti esistenti.")
        if QMessageBox.question(self, "Rimuovi link", message, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) == QMessageBox.Yes:
            remove_link(self.data, self.item, i)
            self.links.bind(self.item["links"], i)
            self.links_changed()


def application():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet((HERE / "style.qss").read_text(encoding="utf-8-sig"))
    return app


if __name__ == "__main__":
    app = application()
    window = Editor(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else DEFAULT_FILE)
    window.show()
    sys.exit(app.exec())
