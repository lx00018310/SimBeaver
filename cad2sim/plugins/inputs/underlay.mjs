// Plan view only. Keep the ordinary top-level entity stream (and its IDs) intact.
export function expandDrawing(db, blocks, points) {
  const entities = [], skipped = {}
  const skip = type => { skipped[type] = (skipped[type] || 0) + 1 }
  function visit(e, transform, prefix, stack) {
    if (e.isVisible === false) return
    if (Math.abs(e.extrusionDirection?.x || 0) + Math.abs(e.extrusionDirection?.y || 0) > 1e-8)
      return skip('tilted')
    const id = prefix + e.handle
    const sign = e.extrusionDirection?.z < 0 ? -1 : 1
    if (e.type === 'INSERT') {
      const b = blocks.get(e.name)
      if (!b || stack.includes(b) || stack.length >= 32) return skip('invalidInsert')
      const p = e.insertionPoint, base = b.basePoint || {x:0,y:0}
      const c = Math.cos(e.rotation || 0), s = Math.sin(e.rotation || 0)
      const rows = e.rowCount || 1, cols = e.columnCount || 1
      for (let r=0;r<rows;r++) for (let k=0;k<cols;k++) {
        const project = ([x,y]) => {
          x = (x-base.x)*(e.xScale??1) + k*(e.columnSpacing||0)
          y = (y-base.y)*(e.yScale??1) + r*(e.rowSpacing||0)
          return transform([sign*(p.x+x*c-y*s),p.y+x*s+y*c])
        }
        const ref = id + (rows*cols>1 ? '['+r+','+k+']' : '') + '/'
        for (const child of b.entities || []) visit(child, project, ref, [...stack,b])
      }
      return
    }
    const row = {id, type:e.type, layer:e.layer, color:e.colorIndex, points:[]}
    let ps
    if (e.type === 'SPLINE' && e.controlPoints?.length > e.degree) {
      row.spline = {control:e.controlPoints.map(p=>transform([p.x,p.y])), degree:e.degree,
        knots:e.knots, weights:e.weights}
    } else if (e.type === 'ELLIPSE') {
      const a=e.majorAxisEndPoint, b=e.axisRatio*sign
      let angle=e.endAngle-e.startAngle
      if (angle<=0) angle+=2*Math.PI
      ps=Array.from({length:65},(_,i)=>{
        const t=e.startAngle+angle*i/64, c=Math.cos(t), s=Math.sin(t)
        return [e.center.x+a.x*c-a.y*b*s,e.center.y+a.y*c+a.x*b*s]
      })
    } else if (['LWPOLYLINE','POLYLINE'].includes(e.type)) {
      ps=[]
      const vs=e.vertices || []
      const closed=!!(e.flag & (e.type==='LWPOLYLINE'?513:1))
      for (let i=0;i<vs.length;i++) {
        const {x,y,bulge:b}=vs[i]
        ps.push([sign*x,y])
        if (!b || (!closed && i===vs.length-1)) continue
        const end=vs[(i+1)%vs.length], dx=end.x-x, dy=end.y-y
        const h=(1-b*b)/(4*b), u=dx/2-dy*h, v=dy/2+dx*h
        const angle=4*Math.atan(b), n=Math.ceil(Math.abs(angle)*16)
        for (let j=1;j<n;j++) {
          const c=Math.cos(angle*j/n), s=Math.sin(angle*j/n)
          ps.push([sign*(x+u-u*c+v*s),y+v-u*s-v*c])
        }
      }
      if (closed && ps.length) ps.push(ps[0])
    } else if (['LINE','ARC','CIRCLE'].includes(e.type)) {
      ps=points(e)
      if (e.type!=='LINE' && sign<0) ps=ps.map(([x,y])=>[-x,y])
    } else return skip(e.type)
    if (ps) row.points=ps.map(transform)
    if (row.spline || row.points.length>1) entities.push(row)
  }
  for (const e of db.entities) visit(e, p=>p, '', [])
  return {entities, skipped, unit:db.header?.INSUNITS}
}
