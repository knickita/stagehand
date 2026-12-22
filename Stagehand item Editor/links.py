"""Trasformazioni locali e controlli dei link del catalogo."""
import math
import sys

from PySide6.QtCore import QLocale, Qt, Signal
from PySide6.QtGui import QQuaternion, QVector3D
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox,
    QPushButton, QVBoxLayout, QWidget,
)

from catalogue import ADDON

# LinkTypes è indipendente da bpy. Usa le definizioni della stessa copia di Stagehand.
sys.path.insert(0, str(ADDON))
try:
    from LinkTypes import StagehandLinkType, default_link_allow_rotations
finally:
    sys.path.pop(0)


def type_name(code):
    try:
        return StagehandLinkType(code).name.replace("_", " ")
    except ValueError:
        return f"Tipo {code}"


def quaternion(pose):
    norm = math.hypot(*pose[3:])
    return QQuaternion(pose[6] / norm, *(v / norm for v in pose[3:6]))


def angles(pose):
    """Eulero XYZ di Blender. In singolarità scegli Z = 0."""
    matrix = quaternion(pose).toRotationMatrix()
    cy = math.hypot(matrix[0, 0], matrix[1, 0])
    y = math.atan2(-matrix[2, 0], cy)
    if cy < 1e-6:
        x, z = math.atan2(-matrix[1, 2], matrix[1, 1]), 0
    else:
        x = math.atan2(matrix[2, 1], matrix[2, 2])
        z = math.atan2(matrix[1, 0], matrix[0, 0])
    return [math.degrees(a) for a in (x, y, z)]


def rotate_axis(values, axis, radians):
    """Premoltiplica XYZW per la rotazione attorno a un asse del modello."""
    if not radians:
        return list(values)
    i, j, k = axis, (axis + 1) % 3, (axis + 2) % 3
    c, s = math.cos(radians / 2), math.sin(radians / 2)
    result = [0.0] * 4
    result[i] = c * values[i] + s * values[3]
    result[j] = c * values[j] - s * values[k]
    result[k] = c * values[k] + s * values[j]
    result[3] = c * values[3] - s * values[i]
    size = math.hypot(*result)
    return [v / size for v in result]


def rotation(x, y, z):
    values = [0.0, 0.0, 0.0, 1.0]
    for axis, degrees in enumerate((x, y, z)):
        values = rotate_axis(values, axis, math.radians(degrees))
    return values


def marker(link):
    pose = link["posdir"]
    q = quaternion(pose)
    r = link.get("displayradius", 0)

    def vector(x, y, z):
        v = q.rotatedVector(QVector3D(x, y, z))
        return [v.x(), v.y(), v.z()]

    plane = link.get("planetype", link.get("planeType", False))
    return dict(p=pose[:3], dir=vector(0, 1, 0), up=vector(0, 0, 1),
                u=vector(r, 0, 0), v=vector(0, 0, r),
                span=link.get("length", 0) if plane or link.get("cylindricaltype") else 0,
                across=vector(link.get("width", 0), 0, 0) if plane else None)


def row(*widgets):
    layout = QHBoxLayout()
    layout.setSpacing(6)
    for widget in widgets:
        layout.addWidget(widget)
    return layout


def button(text, fn):
    btn = QPushButton(text)
    btn.clicked.connect(lambda: fn())
    return btn


class Choice(QComboBox):
    def wheelEvent(self, event):
        event.ignore()


class Number(QDoubleSpinBox):
    def __init__(self, minimum=0, step=0.01, decimals=6):
        super().__init__()
        self.setLocale(QLocale.c())
        self.setDecimals(decimals)
        self.setRange(minimum, 1_000_000)
        self.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self.setSingleStep(step)
        self.setMinimumWidth(55)
        self.setAlignment(Qt.AlignRight)
        self.setKeyboardTracking(False)

    def textFromValue(self, value):
        return super().textFromValue(value).rstrip("0").rstrip(".")

    def valueFromText(self, text):
        return super().valueFromText(text.replace(",", "."))

    def validate(self, text, pos):
        state, _, pos = super().validate(text.replace(",", "."), pos)
        return state, text, pos

    def wheelEvent(self, event):
        event.ignore()


class LinkForm(QWidget):
    changed = Signal()
    selected = Signal(int)
    add = Signal()
    duplicate = Signal()
    remove = Signal()

    def __init__(self):
        super().__init__()
        self.links = []
        self.updating = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel()
        self.title.setObjectName("section")
        self.copy_btn = button("Duplica", self.duplicate.emit)
        self.delete_btn = button("Rimuovi", self.remove.emit)
        self.delete_btn.setObjectName("remove")
        layout.addLayout(row(self.title, button("+ Link", self.add.emit),
                             self.copy_btn, self.delete_btn))
        self.selector = Choice()
        self.selector.setPlaceholderText("Nessun link")
        self.selector.currentIndexChanged.connect(self.select)
        layout.addWidget(self.selector)
        self.details = QWidget()
        form = QFormLayout(self.details)
        form.setContentsMargins(0, 5, 0, 0)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.kind = Choice()
        self.kind.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        for t in StagehandLinkType:
            self.kind.addItem(f"{t.value}   {type_name(t)}", t.value)
        self.kind.currentIndexChanged.connect(self.change_type)
        form.addRow("Tipo", self.kind)

        self.position = [Number(-1e6) for _ in range(3)]
        self.euler = [Number(-1e6, 1, 4) for _ in range(3)]
        for label, inputs in (("Posizione  ·  m", self.position), ("Eulero XYZ  ·  °", self.euler)):
            layout.addWidget(QLabel(label))
            layout.addLayout(row(*inputs))
            for axis, field in enumerate(inputs):
                field.setPrefix("XYZ"[axis] + "  ")
                field.valueChanged.connect(lambda value, a=axis, e=inputs is self.euler:
                                           self.edit_pose(a, e, value))

        self.quat_button = button("Modifica…", self.edit_quaternion)
        layout.addLayout(row(QLabel("Quaternione  ·  XYZW"), self.quat_button))
        self.quat_label = QLabel()
        self.quat_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.quat_label.setObjectName("quaternion")
        layout.addWidget(self.quat_label)
        layout.addWidget(self.details)
        self.mode = Choice()
        for key, label in (("none", "Bloccata"), ("90", "Passi di 90°"), ("free", "Libera")):
            self.mode.addItem(label, key)
        self.mode.currentIndexChanged.connect(
            lambda: self.update_key("allowrotations", self.mode.currentData()))
        form.addRow("Rotazione ammessa", self.mode)
        self.shape = Choice()
        self.shape.addItems(["Punto", "Cilindro", "Piano"])
        self.shape.currentIndexChanged.connect(self.change_shape)
        form.addRow("Forma", self.shape)
        self.measures = {}
        for key, label in (("displayradius", "Raggio"), ("length", "Lunghezza"), ("width", "Larghezza")):
            field = Number()
            field.setSuffix("  m")
            field.valueChanged.connect(lambda v, k=key: self.update_key(k, v))
            self.measures[key] = field
            form.addRow(label, field)
        self.phase = Choice()
        self.phase.addItems(["Nessuna", "L1", "L2", "L3"])
        self.phase.currentIndexChanged.connect(lambda i: self.update_key("phase", i or None))
        form.addRow("Fase", self.phase)

    @property
    def index(self):
        return self.selector.currentIndex()

    @property
    def link(self):
        return self.links[self.index]

    def label(self, i):
        return f"{i}     {type_name(self.links[i]['type'])}"

    def bind(self, links, index=0):
        self.links = links
        self.title.setText(f"LINK  ·  {len(links)}")
        self.selector.blockSignals(True)
        self.selector.clear()
        self.selector.addItems([self.label(i) for i in range(len(links))])
        self.selector.setCurrentIndex(min(index, len(links)-1))
        self.selector.blockSignals(False)
        self.select(self.index)

    def select(self, index):
        enabled = index >= 0
        for w in [self.details, self.quat_button, self.copy_btn, self.delete_btn, self.selector,
                  *self.position, *self.euler]:
            w.setEnabled(enabled)
        self.updating = True
        try:
            link = self.link if enabled else {}
            code = link.get("type", 0)
            if self.kind.findData(code) < 0:
                self.kind.addItem(type_name(code), code)
            self.kind.setCurrentIndex(self.kind.findData(code))
            pose = link.get("posdir", [0, 0, 0, 0, 0, 0, 1])
            self.sync_pose(pose)
            if not enabled:
                self.quat_label.clear()
                self.quat_label.setToolTip("")
            try:
                default = default_link_allow_rotations(code)
            except ValueError:
                default = "none"
            self.mode.setCurrentIndex(self.mode.findData(link.get("allowrotations", default)))
            plane = link.get("planetype", link.get("planeType", False))
            self.shape.setCurrentIndex(2 if plane else 1 if link.get("cylindricaltype") else 0)
            self.phase.setCurrentIndex(int(link.get("phase", 0)))
            for key, box in self.measures.items():
                box.setValue(link.get(key, 0))
            self.show_measures()
        finally:
            self.updating = False
        self.selected.emit(index)

    def show_quaternion(self, pose):
        values = pose[3:]
        cells = [f"{key}  {val: .8f}" for key, val in zip("XYZW", values)]
        self.quat_label.setText("    ".join(cells[:2]) + "\n" + "    ".join(cells[2:]))
        self.quat_label.setToolTip(str(values))

    def sync_pose(self, pose):
        previous = self.updating
        self.updating = True
        try:
            for box, val in zip(self.position + self.euler, pose[:3] + angles(pose)):
                box.setValue(val)
            self.show_quaternion(pose)
        finally:
            self.updating = previous

    def apply_pose(self, pose):
        if self.index >= 0 and pose != self.link["posdir"]:
            self.link["posdir"][:] = pose
            self.sync_pose(pose)
            self.changed.emit()

    def edit_quaternion(self):
        pose = self.link["posdir"]
        dialog = QDialog(self)
        dialog.setWindowTitle("Quaternione del link")
        form = QFormLayout(dialog)
        fields = [QLineEdit(str(v)) for v in pose[3:]]
        for key, field in zip("XYZW", fields):
            field.setMinimumWidth(240)
            form.addRow(key, field)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        while dialog.exec():
            try:
                values = [float(f.text().replace(",", ".")) for f in fields]
                if not 1e-10 <= math.hypot(*values) < math.inf:
                    raise ValueError
            except ValueError:
                QMessageBox.warning(dialog, "Rotazione non valida",
                                    "Inserisci quattro numeri finiti con norma diversa da zero.")
                continue
            self.apply_pose(pose[:3] + values)
            break

    def edit_pose(self, axis, euler, value):
        if self.updating or self.index < 0:
            return
        pose = self.link["posdir"]
        if euler:
            values = rotation(*(box.value() for box in self.euler))
            # q e -q descrivono la stessa rotazione. Mantieni il segno più vicino.
            if sum(a*b for a, b in zip(values, pose[3:])) < 0:
                values = [-v for v in values]
            pose[3:] = values
            self.show_quaternion(pose)
        else:
            pose[axis] = value
        self.changed.emit()

    def place(self, x, y, z):
        if self.index >= 0:
            self.apply_pose([round(v, 6) for v in (x, y, z)] + self.link["posdir"][3:])

    def update_key(self, key, value):
        if self.updating or self.index < 0:
            return
        if value is None:
            self.link.pop(key, None)
        else:
            self.link[key] = value
        self.changed.emit()

    def change_type(self):
        if self.updating or self.index < 0:
            return
        code = self.kind.currentData()
        self.link["type"] = code
        self.selector.setItemText(self.index, self.label(self.index))
        try:
            default = default_link_allow_rotations(code)
        except ValueError:
            pass
        else:
            self.link["allowrotations"] = default
            self.mode.setCurrentIndex(self.mode.findData(default))
            if code == StagehandLinkType.PLANE:
                self.shape.setCurrentIndex(2)
            elif code in (StagehandLinkType.PIPE, StagehandLinkType.LAYHER_GRATTUGIA_F):
                self.shape.setCurrentIndex(1)
            else:
                self.shape.setCurrentIndex(0)
        self.changed.emit()

    def show_measures(self):
        shape = self.shape.currentIndex()
        form = self.details.layout()
        form.setRowVisible(self.measures["length"], shape != 0)
        form.setRowVisible(self.measures["width"], shape == 2)

    def change_shape(self, shape):
        if self.updating or self.index < 0:
            return
        for key in ("planeType", "planetype", "cylindricaltype"):
            self.link.pop(key, None)
        if shape:
            self.link["planetype" if shape == 2 else "cylindricaltype"] = True
        for key, needed in (("length", shape != 0), ("width", shape == 2)):
            if needed:
                self.link.setdefault(key, 0.1)
            else:
                self.link.pop(key, None)
        self.select(self.index)
        self.changed.emit()
