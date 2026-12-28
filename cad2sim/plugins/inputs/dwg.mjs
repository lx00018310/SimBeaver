// Local adapter. Keep the vendor's diagnostic output out of the JSON stream.
import fs from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'
import { pathToFileURL } from 'node:url'
const root = process.argv[3]
const resolve = createRequire(path.join(root, 'package.json')).resolve
const pkg = '@mlightcad/libredwg-web'
const { LibreDwg, Dwg_File_Type } = await import(pathToFileURL(path.join(path.dirname(resolve(pkg)), 'libredwg-web.js')))
const lib = await LibreDwg.create(path.join(root, 'node_modules', pkg, 'wasm') + path.sep)
const bytes = fs.readFileSync(process.argv[2])
const db = lib.convert(lib.dwg_read_data(bytes.buffer.slice(bytes.byteOffset,bytes.byteOffset+bytes.length), Dwg_File_Type.DWG))
const blocks = new Map(db.tables.BLOCK_RECORD.entries.map(b => [b.name, b]))
const xy = p => [p.x,p.y]
function points(e) {
  switch (e.type) {
    case 'LINE': return [xy(e.startPoint), xy(e.endPoint)]
    case 'POLYLINE': case 'LWPOLYLINE': return (e.vertices || []).map(xy)
    case 'ARC': case 'CIRCLE': return Array.from({length:33},(_,i)=>{
      const a=e.type==='ARC'?e.startAngle:0
      const b=e.type==='ARC'?e.endAngle:2*Math.PI
      const t=a+(b-a+(b<a?2*Math.PI:0))*i/32
      return [e.center.x+e.radius*Math.cos(t), e.center.y+e.radius*Math.sin(t)]
    })
    case 'ATTRIB': return e.text?.startPoint?[xy(e.text.startPoint)]:[]
    case 'DIMENSION': return e.textPoint?[xy(e.textPoint)]:[]
    case 'POINT': return e.position?[xy(e.position)]:[]
    case 'HATCH': {
      const edges=e.boundaryPaths?.[0]?.edges
      return e.boundaryPaths?.length===1 && edges?.length && edges.every(a=>a.type===1&&a.start&&a.end)?
        [...edges.map(a=>xy(a.start)),xy(edges.at(-1).end)]:[]
    }
    case 'TEXT': case 'MTEXT': case 'INSERT': return e.insertionPoint?[xy(e.insertionPoint)]:[]
    default: return []
  }
}
const cache = new Map()
function blockBox(e, depth=0) {
  const b=blocks.get(e.name)
  if(!b || depth>10) return points(e)
  if(!cache.has(e.name)){
    let x=Infinity,y=Infinity,u=-Infinity,v=-Infinity
    for(const child of b.entities||[]){
      const pts=child.type==='INSERT'?blockBox(child,depth+1):points(child)
      for(const [i,j] of pts){
        x=Math.min(i,x);y=Math.min(j,y);u=Math.max(i,u);v=Math.max(j,v)
      }
    }
    cache.set(e.name, Number.isFinite(x+y+u+v)?[[x,y],[x,v],[u,v],[u,y],[x,y]]:[])
  }
  const a=e.rotation||0, c=Math.cos(a), s=Math.sin(a), p=e.insertionPoint
  const box=cache.get(e.name)
  return box.length?box.map(([x,y])=>{
    x*=e.xScale??1;y*=e.yScale??1
    return [p.x+x*c-y*s,p.y+x*s+y*c]
  }):points(e)
}
if (process.argv[5] === 'underlay') {
  const {expandDrawing} = await import('./underlay.mjs')
  fs.writeFileSync(process.argv[4],JSON.stringify(expandDrawing(db,blocks,points)))
} else {
const entities=db.entities.map(e=>({
  id:e.handle, type:e.type, layer:e.layer, color:e.colorIndex, name:e.type==='INSERT'?e.name:undefined, text:e.type==='ATTRIB'?e.text?.text:e.text,
  spline:e.type==='SPLINE'&&e.controlPoints?.length?{control:e.controlPoints.map(xy),degree:e.degree,knots:e.knots,weights:e.weights}:undefined,
  points:e.type==='INSERT'?blockBox(e):points(e), closed:e.type.endsWith("POLYLINE")&&!!(e.flag&1),
  insert:e.type==='INSERT'?xy(e.insertionPoint):undefined
}))
fs.writeFileSync(process.argv[4],JSON.stringify({entities,unit:db.header?.INSUNITS}))
}
