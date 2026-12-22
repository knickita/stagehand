import QtQuick
import QtQuick3D
import QtQuick3D.Helpers
import QtQuick3D.AssetUtils
import "Gizmo.js" as Gizmo

Rectangle {
    id: root
    color: "#171e28"
    property alias source: asset.source
    property string hint: ""
    property var markers: []
    property int selected: -1
    property bool showLinks: true
    property bool showGrid: true
    property bool studio: true
    onStudioChanged: setup(asset)
    property real yaw: 32
    property real pitch: -22
    property real distance: 3
    property real extent: 1
    property real floorY: 0
    property vector3d center: Qt.vector3d(0, 0, 0)
    property bool loaded: asset.status === RuntimeLoader.Success
    signal linkClicked(int index)
    signal placed(real x, real y, real z)
    signal dragStarted(int axis, bool rotating)
    signal dragDelta(real amount)
    signal dragFinished(bool cancel)
    property int tool: 1
    property var handles: null
    property var gesture: null
    property int hovered: -1
    property string readout: ""

    function finishDrag(cancel) {
        if (!gesture) return
        gesture = null
        hovered = -1
        readout = ""
        dragFinished(cancel)
        overlay.requestPaint()
    }

    function resetHandles() {
        finishDrag(false)
        handles = null
        hovered = -1
        overlay.requestPaint()
    }

    focus: true
    Keys.onEscapePressed: event => {
        if (gesture) {
            finishDrag(true)
            event.accepted = true
        }
    }
    onToolChanged: resetHandles()
    onHoveredChanged: overlay.requestPaint()
    onSourceChanged: resetHandles()

    function fit() {
        finishDrag(false)
        let lo = asset.bounds.minimum, hi = asset.bounds.maximum
        let diagonal = hi.minus(lo).length()
        if (!loaded || !(diagonal > 0) || !isFinite(diagonal)) return
        extent = diagonal
        floorY = lo.y
        center = lo.plus(hi).times(0.5)
        distance = extent * 1.65 * Math.max(1, height / Math.max(1, width))
        yaw = 32
        pitch = -22
        overlay.requestPaint()
    }

    function setup(node) {
        if (node instanceof Model) {
            node.pickable = true
            for (let material of node.materials) {
                if (material instanceof PrincipledMaterial) {
                    if (!originals.has(material))
                        originals.set(material, [material.baseColor, material.metalness, material.roughness])
                    const values = originals.get(material)
                    material.baseColor = studio ? "#92a4b8" : values[0]
                    material.metalness = studio ? 0.1 : values[1]
                    material.roughness = studio ? 0.63 : values[2]
                }
            }
        }
        for (let child of node.children) setup(child)
    }

    property var originals: new Map()
    Timer { id: frameTimer; interval: 120; onTriggered: root.fit() }
    View3D {
        id: view
        anchors.fill: parent
        camera: cam
        environment: SceneEnvironment {
            antialiasingMode: SceneEnvironment.MSAA
            antialiasingQuality: SceneEnvironment.High
        }
        Node {
            position: root.center
            eulerRotation.y: root.yaw
            Node {
                eulerRotation.x: root.pitch
                PerspectiveCamera {
                    id: cam
                    z: root.distance
                    fieldOfView: 42
                    clipNear: Math.max(0.00001, root.distance / 1000)
                    clipFar: root.distance + root.extent * 20
                    onSceneTransformChanged: overlay.requestPaint()
                }
                DirectionalLight {
                    eulerRotation: Qt.vector3d(-32, -28, 0)
                    brightness: 1.45
                    ambientColor: "#999fa9"
                }
                DirectionalLight {
                    eulerRotation: Qt.vector3d(30, 115, 0)
                    brightness: 1.1
                }
            }
        }
        RuntimeLoader {
            id: asset
            onBoundsChanged: frameTimer.restart()
            onStatusChanged: {
                root.originals.clear()
                if (asset.status !== RuntimeLoader.Success) return
                Qt.callLater(root.setup, asset)
                frameTimer.restart()
            }
        }
        Model {
            visible: root.showGrid && root.loaded
            y: root.floorY - root.extent * 0.005
            eulerRotation.x: -90
            geometry: GridGeometry {
                horizontalLines: 41
                verticalLines: 41
                horizontalStep: root.extent / 10
                verticalStep: root.extent / 10
            }
            materials: DefaultMaterial {
                lighting: DefaultMaterial.NoLighting
                diffuseColor: "#35404e"
            }
        }
    }

    // Stagehand usa Z verso l'alto, glTF e Qt usano Y verso l'alto.
    function scene(p) { return Qt.vector3d(p[0], p[2], -p[1]) }
    function project(p) { return view.mapFrom3DScene(scene(p)) }

    onMarkersChanged: overlay.requestPaint()
    onSelectedChanged: resetHandles()
    onShowLinksChanged: resetHandles()
    onLoadedChanged: overlay.requestPaint()
    Canvas {
        id: overlay
        anchors.fill: parent
        onPaint: {
            const c = getContext("2d")
            c.clearRect(0, 0, width, height)
            root.handles = null
            if (!root.loaded || !root.showLinks) return
            function line(a, b, color, w) {
                if (a.z < 0 || b.z < 0) return
                c.beginPath()
                c.moveTo(a.x, a.y)
                c.lineTo(b.x, b.y)
                c.strokeStyle = color
                c.lineWidth = w
                c.stroke()
            }
            function draw(i) {
                const m = root.markers[i], a = root.project(m.p)
                if (a.z < 0) return
                const active = i === root.selected
                const color = active ? "#ffbc62" : "#62e0d1"
                if (active) {
                    const p = root.scene(m.p)
                    let prev
                    for (let j = 0; j <= 48; j++) {
                        const t = j * Math.PI / 24
                        const next = view.mapFrom3DScene(p.plus(root.scene(m.u).times(Math.cos(t)))
                                                           .plus(root.scene(m.v).times(Math.sin(t))))
                        if (j) line(prev, next, color, 1.5)
                        prev = next
                    }
                    if (m.span) {
                        const end = p.plus(root.scene(m.dir).times(m.span))
                        const b = view.mapFrom3DScene(end)
                        if (m.across) {
                            const widthVector = root.scene(m.across)
                            const left = view.mapFrom3DScene(p.plus(widthVector))
                            const right = view.mapFrom3DScene(end.plus(widthVector))
                            line(a, left, color, 2)
                            line(left, right, color, 2)
                            line(right, b, color, 2)
                        }
                        line(a, b, color, 2.5)
                    }
                    const g = Gizmo.geometry(view,cam,p,root.tool)
                    root.handles = g
                    if (g) {
                        Gizmo.drawHandles(c,g,root.hovered)
                        Gizmo.orientation(c,g,view,root.scene(m.dir),root.scene(m.up),false)
                    }
                } else if (root.tool === 0) {
                    const g = Gizmo.geometry(view,cam,root.scene(m.p),0)
                    if (g) Gizmo.orientation(c,g,view,root.scene(m.dir),root.scene(m.up),true)
                }
                c.beginPath()
                c.arc(a.x, a.y, active ? 12 : 10, 0, 2 * Math.PI)
                c.fillStyle = active ? color : "#122932"
                c.fill()
                c.strokeStyle = active ? "#39291c" : color
                c.lineWidth = 1.6
                c.stroke()
                c.fillStyle = active ? "#182232" : "#affff5"
                c.font = "bold 12px 'Segoe UI'"
                c.textAlign = "center"
                c.textBaseline = "middle"
                c.fillText(String(i), a.x, a.y)
            }
            for (let i = 0; i < root.markers.length; i++)
                if (i !== root.selected) draw(i)
            if (root.selected >= 0 && root.selected < root.markers.length) draw(root.selected)
        }
    }

    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.LeftButton | Qt.MiddleButton
        property real lastX
        property real lastY
        hoverEnabled: true
        cursorShape: root.gesture ? Qt.ClosedHandCursor :
                     root.hovered >= 0 ? Qt.OpenHandCursor : Qt.ArrowCursor
        property bool grabbed: false
        onExited: if (!root.gesture) root.hovered = -1
        onPressed: mouse => {
            root.forceActiveFocus()
            lastX = mouse.x
            lastY = mouse.y
            grabbed = false
            if (mouse.button !== Qt.LeftButton || (mouse.modifiers & Qt.ShiftModifier)) return
            const hit = Gizmo.pick(root.handles, mouse.x,mouse.y)
            if (!hit) return
            Gizmo.begin(hit,view,cam)
            root.gesture = hit
            root.hovered = hit.i
            root.dragStarted(hit.i, root.tool === 2)
        }
        onReleased: mouse => {
            if (mouse.button === Qt.LeftButton) root.finishDrag(false)
        }
        onCanceled: root.finishDrag(true)
        onPositionChanged: mouse => {
            if (root.gesture) {
                if (!grabbed && Math.hypot(mouse.x-lastX,mouse.y-lastY) < 2) return
                grabbed = true
                const value = Gizmo.drag(root.gesture,view,cam,mouse.x,mouse.y)
                root.readout = "XYZ"[root.gesture.i] + "   " +
                    (root.tool === 2 ? (value*180/Math.PI).toFixed(2)+"°" : value.toFixed(5)+" m")
                root.dragDelta(value)
                return
            }
            if (!(mouse.buttons & Qt.MiddleButton)) {
                const hit = Gizmo.pick(root.handles, mouse.x,mouse.y)
                root.hovered = hit ? hit.i : -1
                return
            }
            root.hovered = -1
            const dx = mouse.x - lastX, dy = mouse.y - lastY
            if (mouse.modifiers & Qt.ShiftModifier) {
                const k = root.distance * 0.768 / height
                root.center = root.center.plus(cam.right.times(-dx*k)).plus(cam.up.times(dy*k))
            } else {
                root.yaw -= dx * 0.4
                root.pitch = Math.max(-89.9, Math.min(89.9, root.pitch - dy * 0.4))
            }
            lastX = mouse.x
            lastY = mouse.y
        }
        onWheel: wheel => {
            if (root.gesture) return
            root.distance = Math.max(root.extent * 0.01, Math.min(root.extent * 40,
                root.distance * Math.pow(0.85, wheel.angleDelta.y / 120)))
        }
        onClicked: mouse => {
            if (grabbed || mouse.button !== Qt.LeftButton || !root.loaded || !root.showLinks) return
            if ((mouse.modifiers & Qt.ShiftModifier) && root.selected >= 0) {
                const hit = view.pick(mouse.x, mouse.y)
                if (hit.objectHit) {
                    const p = hit.scenePosition
                    root.placed(p.x, -p.z, p.y)
                }
                return
            }
            let best = 15, index = -1
            for (let i = 0; i < root.markers.length; i++) {
                const p = root.project(root.markers[i].p)
                const dist = Math.hypot(mouse.x - p.x, mouse.y - p.y)
                if (p.z >= 0 && dist < best) { best = dist; index = i }
            }
            if (index >= 0) root.linkClicked(index)
        }
    }
    Rectangle {
        anchors.top: parent.top
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.topMargin: 12
        color: "#e5101925"
        radius: 5
        width: status.width + 26
        height: 32
        visible: root.hovered >= 0
        Text {
            id: status
            anchors.centerIn: parent
            color: "white"
            text: root.readout || ((root.tool === 2 ? "Ruota " : "Sposta ") +
                  ("XYZ"[root.hovered] || ""))
        }
    }
    Text {
        anchors.centerIn: parent
        width: parent.width - 40
        wrapMode: Text.Wrap
        horizontalAlignment: Text.AlignHCenter
        color: "#b1bfce"
        font.pixelSize: 15
        text: root.hint || (asset.status === RuntimeLoader.Error ? asset.errorString : "")
    }
}
