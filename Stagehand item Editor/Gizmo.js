// Gli assi sono quelli del modello Stagehand, espressi nello spazio di Qt Quick 3D.
const colors = ["#ff636c", "#77db7c", "#62aaff"]
function axes() {
    return [Qt.vector3d(1,0,0), Qt.vector3d(0,0,-1), Qt.vector3d(0,1,0)]
}

function distance(a,b) { return Math.hypot(a.x-b.x, a.y-b.y) }

// Punti condivisi tra disegno e selezione delle maniglie.
function geometry(view, cam, p, mode) {
    const center = view.mapFrom3DScene(p)
    const depth = p.minus(cam.scenePosition).dotProduct(cam.forward)
    if (depth <= cam.clipNear || !view.height) return null
    const unit = 2 * Math.tan(cam.fieldOfView * Math.PI / 360) / view.height
    const scale = depth * unit
    const basis = axes()
    const lines = []
    const size = scale * (mode === 2 ? 92 : 113)
    if (mode) {
        for (let i=0; i<3; ++i) {
            const points = []
            if (mode === 1) {
                const end = view.mapFrom3DScene(p.plus(basis[i].times(size)))
                if (distance(center,end) > 20) points.push(center, end)
            } else {
                const u = basis[(i+1)%3], v = basis[(i+2)%3]
                for (let j=0; j<=96; ++j) {
                    const t = j*Math.PI/48
                    const point = p.plus(u.times(Math.cos(t)*size)).plus(v.times(Math.sin(t)*size))
                    points.push(view.mapFrom3DScene(point))
                }
            }
            lines.push(points)
        }
    }
    return {p, center, basis, mode, lines, depth, unit, scale, size}
}

function pick(g,x,y) {
    if (!g || !g.mode || distance(g.center, {x,y}) < 16) return null
    let best = g.mode === 1 ? 12 : 8
    let hit = null
    for (let i=0; i<3; ++i) {
        const points = g.lines[i]
        for (let j=1; j<points.length; ++j) {
            const a = points[j-1], b = points[j]
            const dx = b.x-a.x, dy = b.y-a.y
            const length2 = dx*dx + dy*dy
            if (length2 < 0.0001) continue
            const limit = g.mode === 1 ? 1 + 16/Math.sqrt(length2) : 1
            const t = Math.max(0, Math.min(limit, ((x-a.x)*dx + (y-a.y)*dy)/length2))
            const d = Math.hypot(x-a.x-t*dx, y-a.y-t*dy)
            if (d < best) {
                best = d
                hit = {g, i, x, y, dx, dy, length2, delta:0, axis:g.basis[i]}
            }
        }
    }
    return hit
}

// Intersezione tra il raggio del puntatore e il piano dell'anello.
function radial(hit, view, cam, x, y) {
    const g = hit.g
    const ray = cam.forward.plus(cam.right.times((x-view.width/2)*g.unit))
                           .plus(cam.up.times((view.height/2-y)*g.unit))
    const offset = g.p.minus(cam.scenePosition)
    const denom = ray.dotProduct(hit.axis)
    if (Math.abs(denom) < 0.0001) return null
    const t = offset.dotProduct(hit.axis)/denom
    const vector = ray.times(t).minus(offset)
    return t > 0 && vector.length() > g.scale*2 ? vector.normalized() : null
}

function begin(hit,view,cam) {
    if (hit.g.mode === 2) {
        const normal = hit.g.p.minus(cam.scenePosition).normalized().dotProduct(hit.axis)
        hit.edge = Math.abs(normal) < 0.08
        hit.prev = radial(hit,view,cam,hit.x,hit.y)
    }
}

// Il delta è sempre relativo alla posa alla pressione del mouse.
function drag(hit,view,cam,x,y) {
    const g = hit.g
    const along = (x-hit.x)*hit.dx + (y-hit.y)*hit.dy
    if (g.mode === 1) {
        // Inverti la proiezione prospettica del segmento sull'asse.
        const u = along/hit.length2
        const dz = hit.axis.dotProduct(cam.forward)*g.size
        const denom = g.depth + dz*(1-u)
        if (denom > g.depth*0.05) hit.delta = g.size*u*g.depth/denom
    } else if (hit.edge) {
        // Di taglio, usa la tangente proiettata dell'arco selezionato.
        hit.delta = along / (Math.sqrt(hit.length2)*92)
    } else {
        const next = radial(hit,view,cam,x,y)
        if (next && hit.prev) {
            const sin = hit.axis.dotProduct(hit.prev.crossProduct(next))
            hit.delta += Math.atan2(sin, hit.prev.dotProduct(next))
        }
        if (next) hit.prev = next
    }
    return hit.delta
}

function stroke(c,a,b,color,width) {
    c.beginPath()
    c.moveTo(a.x,a.y)
    c.lineTo(b.x,b.y)
    c.strokeStyle = color
    c.lineWidth = width
    c.stroke()
}

function arrow(c,a,b,color,width) {
    const length = distance(a,b)
    if (length < 4) return
    const ux = (b.x-a.x)/length, uy = (b.y-a.y)/length
    const tip = Math.min(length*0.35, 3.6*width)
    for (const outline of [true,false]) {
        const ink = outline ? "#101925" : color
        const w = width + (outline ? 2 : 0)
        stroke(c,a,b,ink,w)
        for (const side of [-0.5,0.5])
            stroke(c,b,{x:b.x-tip*(ux+side*uy), y:b.y-tip*(uy-side*ux)},ink,w)
    }
}

function badge(c,p,text,color) {
    const width = text.length === 1 ? 18 : 32
    c.fillStyle = "#101925"
    c.fillRect(p.x-width/2,p.y-9,width,18)
    c.fillStyle = color
    c.font = "bold 12px 'Segoe UI'"
    c.textAlign = "center"
    c.textBaseline = "middle"
    c.fillText(text,p.x,p.y)
}

function drawHandles(c,g,active) {
    for (let i=0; i<g.lines.length; ++i) {
        const points = g.lines[i]
        if (!points.length) continue
        const color = i === active ? "#ffffff" : colors[i]
        if (g.mode === 1) {
            const a = points[0], b = points[1]
            arrow(c,a,b,color,4)
            const f = 14/distance(a,b)
            badge(c,{x:b.x+(b.x-a.x)*f,y:b.y+(b.y-a.y)*f},"XYZ"[i],color)
        } else {
            for (const outline of [true,false]) {
                c.beginPath()
                c.moveTo(points[0].x,points[0].y)
                for (let j=1; j<points.length; ++j)
                    c.lineTo(points[j].x,points[j].y)
                c.strokeStyle = outline ? "#101925" : color
                c.lineWidth = (i === active ? 4 : 2.5) + (outline ? 2 : 0)
                c.stroke()
            }
        }
    }
}

function orientation(c,g,view,dir,up,compact) {
    const labels = []
    for (const [vector,name,color] of [[dir,"DIR","#ffbc62"],[up,"UP","#54f3ed"]]) {
        const end = view.mapFrom3DScene(g.p.plus(vector.times((compact ? 36 : 64)*g.scale)))
        arrow(c,g.center,end,color,compact ? 1.8 : 2.7)
        if (compact) continue
        const dx = end.x-g.center.x, dy = end.y-g.center.y
        const k = 23/Math.max(1,Math.hypot(dx,dy))
        const pos = {x:end.x-dy*k,y:end.y+dx*k}
        if (distance(pos,g.center)<26) pos.x += pos.x<g.center.x ? -30 : 30
        if (labels.length && Math.abs(labels[0].x-pos.x)<34 && Math.abs(labels[0].y-pos.y)<19)
            pos.y += pos.y < labels[0].y ? -20 : 20
        labels.push(pos)
        badge(c,pos,name,color)
    }
}
