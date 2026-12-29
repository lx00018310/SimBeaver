// Local adapter. Keep the vendor's diagnostic output out of the JSON stream.
import fs from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'
import { pathToFileURL } from 'node:url'

const xy = p => [p.x, p.y]

export function polylinePoints(e, sagittaTol = 0.1) {
  const vs = e.vertices || []
  if (!vs.length) return []
  const closed = !!(e.flag & (e.type === 'LWPOLYLINE' ? 513 : 1))
  const out = []
  for (let i = 0; i < vs.length; i++) {
    const v0 = vs[i]
    const x = v0.x
    const y = v0.y
    const b = v0.bulge || 0
    out.push([x, y])
    if (!b || (!closed && i === vs.length - 1)) continue
    const end = vs[(i + 1) % vs.length]
    const dx = end.x - x
    const dy = end.y - y
    const chord = Math.hypot(dx, dy)
    if (chord <= 1e-9) continue
    const h = (1 - b * b) / (4 * b)
    const u = dx / 2 - dy * h
    const v = dy / 2 + dx * h
    const angle = 4 * Math.atan(b)
    const radius = (chord * (1 + b * b)) / (4 * Math.abs(b))
    let n = Math.ceil(Math.abs(angle) * 16)
    if (radius > sagittaTol) {
      const cosVal = Math.max(-1, Math.min(1, 1 - sagittaTol / radius))
      const stepAngle = 2 * Math.acos(cosVal)
      if (stepAngle > 1e-6) {
        n = Math.max(n, Math.ceil(Math.abs(angle) / stepAngle))
      }
    }
    n = Math.max(4, n)
    if (n > 100000) throw new Error("曲线细分超过上限，请检查单位和半径")
    for (let j = 1; j < n; j++) {
      const c = Math.cos((angle * j) / n)
      const s = Math.sin((angle * j) / n)
      out.push([x + u - u * c + v * s, y + v - u * s - v * c])
    }
  }
  if (closed && out.length) out.push(out[0])
  return out
}

export function extractLeader(e) {
  if (e.type === 'LEADER') {
    const pts = (e.vertices || []).map(xy)
    return {
      points: pts,
      arrow: pts.length ? pts[0] : undefined,
      text_point: pts.length ? pts[pts.length - 1] : undefined,
      text: e.text || undefined,
    }
  }
  if (e.type === 'MLEADER') {
    const ctx = e.contextData || {}
    const leaderObj = ctx.leaders?.[0]
    const lineObj = leaderObj?.leaderLines?.[0]
    const rawVerts = lineObj?.vertices || leaderObj?.vertices || e.vertices || []
    const pts = rawVerts.map(xy)
    if (leaderObj?.lastLeaderLinePoint && pts.length) {
      pts.push(xy(leaderObj.lastLeaderLinePoint))
    }
    const text = e.text || ctx.text?.string || ctx.mtext?.text || e.mtext?.text || undefined
    const textPt = ctx.text?.location || ctx.mtext?.location || e.textLocation || (pts.length ? { x: pts[pts.length - 1][0], y: pts[pts.length - 1][1] } : null)
    return {
      points: pts.length ? pts : (textPt ? [xy(textPt)] : []),
      arrow: pts.length ? pts[0] : undefined,
      text_point: textPt ? xy(textPt) : undefined,
      text,
    }
  }
  return null
}

function unitTolerance(db, override) {
  return 0.1 / (override || ({1:25.4,2:304.8,4:1,5:10,6:1000,7:1e6})[db.header?.INSUNITS] || 1)
}

export function points(e, tolerance=0.1) {
  const sign = e.extrusionDirection?.z < 0 ? -1 : 1
  switch (e.type) {
    case 'LINE': return [xy(e.startPoint), xy(e.endPoint)]
    case 'POLYLINE': case 'LWPOLYLINE':
      return polylinePoints(e, tolerance).map(([x,y]) => [sign*x,y])
    case 'ARC': case 'CIRCLE': case 'ELLIPSE': {
      const ellipse = e.type === 'ELLIPSE'
      const axis = ellipse ? e.majorAxisEndPoint : {x:e.radius, y:0}
      const radius = Math.hypot(axis.x, axis.y)
      const a = e.type === 'CIRCLE' ? 0 : e.startAngle
      const b = e.type === 'CIRCLE' ? 2*Math.PI : e.endAngle
      const span = b-a + (b<=a ? 2*Math.PI : 0)
      const step = radius > tolerance ? 2*Math.acos(1-tolerance/radius) : Math.PI
      const n = Math.max(32, Math.ceil(span/step))
      if (n > 100000) throw new Error("曲线细分超过上限，请检查单位和半径")
      return Array.from({length:n+1}, (_,i) => {
        const t = a + span*i/n, c = Math.cos(t), s = Math.sin(t)
        const ratio = ellipse ? e.axisRatio*sign : 1
        return [(ellipse ? 1 : sign)*(e.center.x+axis.x*c-axis.y*ratio*s), e.center.y+axis.y*c+axis.x*ratio*s]
      })
    }
    case 'ATTRIB': return e.text?.startPoint ? [xy(e.text.startPoint)] : (e.insertionPoint ? [xy(e.insertionPoint)] : [])
    case 'DIMENSION': return e.textPoint ? [xy(e.textPoint)] : []
    case 'POINT': return e.position ? [xy(e.position)] : []
    case 'LEADER': case 'MLEADER': return extractLeader(e)?.points || []
    case 'HATCH': {
      const edges = e.boundaryPaths?.[0]?.edges
      return e.boundaryPaths?.length === 1 && edges?.length && edges.every(a => a.type === 1 && a.start && a.end)
        ? [...edges.map(a => xy(a.start)), xy(edges.at(-1).end)] : []
    }
    case 'TEXT': case 'MTEXT': case 'INSERT': return e.insertionPoint ? [xy(e.insertionPoint)] : []
    default: return []
  }
}

function makeBlockProject(e, b, parentTransform = pt => pt) {
  const base = b?.basePoint || { x: 0, y: 0 }
  const a = e.rotation || 0
  const c = Math.cos(a)
  const s = Math.sin(a)
  const sx = e.xScale ?? 1
  const sy = e.yScale ?? 1
  const p = e.insertionPoint || { x: 0, y: 0 }
  return ([lx, ly]) => {
    const dx = (lx - base.x) * sx
    const dy = (ly - base.y) * sy
    return parentTransform([(e.extrusionDirection?.z < 0 ? -1 : 1)*(p.x + dx * c - dy * s), p.y + dx * s + dy * c])
  }
}

export function blockLocalBounds(name, blocks, cache, depth = 0) {
  const b = blocks.get(name)
  if (!b || depth > 10) return null
  if (cache.has(name)) return cache.get(name)
  const base = b.basePoint || { x: 0, y: 0 }
  let x = Infinity, y = Infinity, u = -Infinity, v = -Infinity
  for (const child of b.entities || []) {
    if (child.isVisible === false) continue
    let pts = []
    if (child.type === 'INSERT') {
      pts = blockBox(child, blocks, cache, depth + 1)
    } else {
      pts = points(child)
    }
    for (const [i, j] of pts) {
      const rx = i - base.x
      const ry = j - base.y
      x = Math.min(rx, x); y = Math.min(ry, y); u = Math.max(rx, u); v = Math.max(ry, v)
    }
  }
  const result = Number.isFinite(x + y + u + v)
    ? { corners: [[x, y], [x, v], [u, v], [u, y], [x, y]], width: u - x, height: v - y }
    : null
  cache.set(name, result)
  return result
}

export function blockBox(e, blocks, cache = new Map(), depth = 0) {
  const b = blocks.get(e.name)
  if (!b || depth > 10) return points(e)
  const local = blockLocalBounds(e.name, blocks, cache, depth)
  if (!local) return points(e)
  const a = e.rotation || 0, c = Math.cos(a), s = Math.sin(a)
  const sx = e.xScale ?? 1, sy = e.yScale ?? 1
  const p = e.insertionPoint || { x: 0, y: 0 }
  return local.corners.map(([rx, ry]) => {
    const dx = rx * sx
    const dy = ry * sy
    return [(e.extrusionDirection?.z < 0 ? -1 : 1)*(p.x + dx * c - dy * s), p.y + dx * s + dy * c]
  })
}

export function extractBlockTexts(e, blocks, parentTransform = pt => pt, depth = 0) {
  const attributes = []
  const nested_texts = []
  const rawAttribs = e.attribs || e.attributes || []
  for (const a of rawAttribs) {
    const txt = typeof a === 'string' ? a : (a?.text?.text ?? a?.text ?? '')
    if (txt) attributes.push(String(txt))
  }
  const b = blocks.get(e.name)
  if (!b || depth > 10) return { attributes, nested_texts }
  const project = makeBlockProject(e, b, parentTransform)
  for (const child of b.entities || []) {
    if (child.isVisible === false) continue
    if (child.type === 'TEXT' || child.type === 'MTEXT') {
      const txt = child.text || ''
      if (txt) {
        const pt = child.insertionPoint ? project(xy(child.insertionPoint)) : project([0, 0])
        nested_texts.push({ text: String(txt), point: pt, type: child.type, layer: child.layer || e.layer })
        attributes.push(String(txt))
      }
    } else if (child.type === 'ATTRIB') {
      const txt = child.text?.text ?? child.text ?? ''
      if (txt) {
        const pt = child.text?.startPoint ? project(xy(child.text.startPoint)) : (child.insertionPoint ? project(xy(child.insertionPoint)) : project([0, 0]))
        nested_texts.push({ text: String(txt), point: pt, type: 'ATTRIB', layer: child.layer || e.layer })
        attributes.push(String(txt))
      }
    } else if (child.type === 'INSERT') {
      const sub = extractBlockTexts(child, blocks, project, depth + 1)
      attributes.push(...sub.attributes)
      nested_texts.push(...sub.nested_texts)
    }
  }
  return { attributes, nested_texts }
}

export function convertDatabase(db, override) {
  const tolerance = unitTolerance(db, override)
  const blocks = new Map((db.tables?.BLOCK_RECORD?.entries || []).map(b => [b.name, b]))
  const cache = new Map()
  const entities = []
  for (const e of db.entities || []) {
    const isInsert = e.type === 'INSERT'
    const isLeader = e.type === 'LEADER' || e.type === 'MLEADER'
    const leaderInfo = isLeader ? extractLeader(e) : null
    let attributes
    let nested_texts
    let local_size
    if (isInsert) {
      const extracted = extractBlockTexts(e, blocks)
      if (extracted.attributes.length) attributes = extracted.attributes
      if (extracted.nested_texts.length) nested_texts = extracted.nested_texts
      const local = blockLocalBounds(e.name, blocks, cache)
      if (local) {
        const w = Math.abs(local.width * (e.xScale ?? 1))
        const h = Math.abs(local.height * (e.yScale ?? 1))
        local_size = [Math.round(w * 1000) / 1000, Math.round(h * 1000) / 1000]
      }
    }
    const row = {
      id: e.handle,
      type: e.type,
      layer: e.layer,
      color: e.colorIndex,
      name: isInsert ? e.name : undefined,
      text: isLeader ? leaderInfo?.text : (e.type === 'ATTRIB' ? (e.text?.text ?? e.text) : e.text),
      attributes,
      nested_texts,
      local_size,
      rotation: isInsert ? (e.rotation || 0) : undefined,
      arrow: leaderInfo?.arrow,
      text_point: leaderInfo?.text_point,
      spline: e.type === 'SPLINE' && e.controlPoints?.length
        ? { control: e.controlPoints.map(xy), degree: e.degree, knots: e.knots, weights: e.weights }
        : undefined,
      points: isInsert ? blockBox(e, blocks, cache) : (isLeader ? (leaderInfo?.points || []) : points(e, tolerance)),
      closed: e.type.endsWith('POLYLINE') && !!(e.flag & (e.type === 'LWPOLYLINE' ? 513 : 1)),
      insert: isInsert && e.insertionPoint ? xy(e.insertionPoint) : undefined,
    }
    entities.push(row)
  }
  return { entities, unit: db.header?.INSUNITS }
}

const isMain = process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href
if (isMain) {
  const root = process.argv[3]
  const resolve = createRequire(path.join(root, 'package.json')).resolve
  const pkg = '@mlightcad/libredwg-web'
  const { LibreDwg, Dwg_File_Type } = await import(pathToFileURL(path.join(path.dirname(resolve(pkg)), 'libredwg-web.js')))
  const lib = await LibreDwg.create(path.join(root, 'node_modules', pkg, 'wasm') + path.sep)
  const bytes = fs.readFileSync(process.argv[2])
  const db = lib.convert(lib.dwg_read_data(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.length), Dwg_File_Type.DWG))
  const blocks = new Map(db.tables.BLOCK_RECORD.entries.map(b => [b.name, b]))
  if (process.argv[5] === 'underlay') {
    const { expandDrawing } = await import('./underlay.mjs')
    fs.writeFileSync(process.argv[4], JSON.stringify(expandDrawing(db, blocks, e => points(e, unitTolerance(db, Number(process.argv[6]))))))
  } else {
    fs.writeFileSync(process.argv[4], JSON.stringify(convertDatabase(db, Number(process.argv[6]))))
  }
}
