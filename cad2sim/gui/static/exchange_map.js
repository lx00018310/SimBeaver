// Drawing and simulation share one uniform transform from CAD mm to screen pixels.
const layout=G.layout, nodes=layout.nodes_mm, mapSvg=$('map'), paper=$('paper')
const ink=G.ink.map(d=>new Path2D(d))
const elevations=G.elevations
let raised=elevations.length>0
const stations=Object.entries(layout.slots).flatMap(([line,ids])=>ids.map((id,i)=>({line,id,slot:i+1})))
const site={x:0,y:0,k:1,w:0,h:0,view:'work'}
function project([x,y]) {
  return [(x-site.x)*site.k+site.w/2,(site.y-y)*site.k+site.h/2]
}
const screen=id=>project(nodes[id])
function lengthM(ids) {
  return ids.slice(1).reduce((d,id,i)=>{
    const [x,y]=nodes[id], [u,v]=nodes[ids[i]]
    return d+Math.hypot(x-u,y-v)
  },0)/1000
}
function fit(view) {
  if (!mapSvg.clientWidth) return
  site.view=view
  site.w=mapSvg.clientWidth
  site.h=mapSvg.clientHeight
  const coords=Object.values(nodes), xs=coords.map(p=>p[0]), ys=coords.map(p=>p[1])
  let [l,b,r,u]=view==='work'?[Math.min(...xs),Math.min(...ys),Math.max(...xs),Math.max(...ys)]:view==='area'?G.area:G.bounds
  const pad=Math.max(view==='work'?Math.max(r-l,u-b)*.085:0,(elevations.at(-1)?.height_mm||0)*.5)
  site.x=(l+r)/2
  site.y=(b+u)/2
  site.k=Math.min((site.w-32)/Math.max(1,r-l+2*pad),(site.h-64)/Math.max(1,u-b+2*pad))
  site.base=site.k
  for(const id of ['area','work','whole']) {
    if($(id)) $(id).setAttribute('aria-pressed',String(id==='whole'?view==='all':id===view))
  }
  repaint()
}
function badge(x,y,label,bg,fg='white') {
  const w=14+Array.from(label).reduce((n,v)=>n+(v.charCodeAt(0)>127?12:7),0)
  return box(x-w/2,y-11,w,22,bg,'none',5)+txt(x,y+4,esc(label),fg,12,600)
}
// Oblique projection. Z displaces only the upper edges, leaving the XY plane unchanged.
function drawElevation(c,shape,height,dpi) {
  const layer=document.createElement('canvas')
  layer.width=paper.width
  layer.height=paper.height
  const face=layer.getContext('2d')
  face.setTransform(c.getTransform())
  face.lineWidth=1/site.k
  face.strokeStyle='#426b84'
  face.stroke(shape)
  const dx=.24*height*site.k*dpi, dy=-.5*height*site.k*dpi
  const n=Math.max(1,Math.min(paper.height,Math.ceil(Math.abs(dy))))
  // Sweep the actual CAD linework, without substituting block bounding boxes.
  c.save()
  c.resetTransform()
  face.resetTransform()
  // Double the swept strip on each pass, even at high zoom.
  for(let step=1;step<n;step*=2) {
    const offset=Math.min(step,n-step)
    face.drawImage(layer,dx*offset/n,dy*offset/n)
  }
  c.globalAlpha=.70
  c.drawImage(layer,0,0)
  c.restore()
  c.save()
  c.translate(.24*height,-.5*height)
  c.lineWidth=2.3/site.k
  c.strokeStyle='#c3e7ee'
  c.stroke(shape)
  c.lineWidth=.85/site.k
  c.strokeStyle='#164e64'
  c.stroke(shape)
  c.restore()
}
function projection(on) {
  raised=on
  $('plan').setAttribute('aria-pressed',String(!on))
  $('relief').setAttribute('aria-pressed',String(on))
  const report=G.geometry_check
  const info=on?'按标高投影 · 未绑定图元保留平面':elevations.length?'原图等比俯视':'仅俯视核图 · 未提供标高'
  $('geometry').textContent=info+' · 参考线覆盖 '+report.verified_segments+' 段 · 推算 '+report.estimated_segments+' 段'+
    (report.verified_segments?'':' · 整网待核')
  if(site.w) repaint()
}
function repaint() {
  const dpi=Math.min(2,window.devicePixelRatio||1)
  paper.width=site.w*dpi
  paper.height=site.h*dpi
  const c=paper.getContext('2d')
  c.scale(dpi,dpi)
  c.translate(site.w/2,site.h/2)
  c.scale(site.k,site.k)
  c.translate(-site.x,site.y)
  const [l,b,r,u]=G.bounds
  c.save()
  c.beginPath()
  c.rect(l,-u,r-l,u-b)
  c.clip()
  for(const i of [1,0]) {
    c.lineWidth=(i ? .68 : 1)/site.k
    c.strokeStyle=i?'#7992a3':'#476379'
    c.stroke(ink[i])
  }
  c.restore()
  elevations.forEach((layer,i)=>{
    if(raised) drawElevation(c,ink[i+2],layer.height_mm,dpi)
    else {
      c.strokeStyle='#476379'
      c.lineWidth=1/site.k
      c.stroke(ink[i+2])
    }
  })
  const scale=10**Math.floor(Math.log10(100/site.k))
  const mm=scale*([5,2,1].find(n=>scale*n*site.k<=100)||1)
  $('scale').style.width=mm*site.k+'px'
  $('scale').textContent=+(mm/1000).toPrecision(3)+' m'
  let road=''
  for (const {a,b,estimated} of layout.links)
    road+=path([screen(a),screen(b)],estimated?'#b26220':'#148276',2.5,estimated?'5 4':'')
  $('road').innerHTML=road
  $('road').style.display=$('routes').checked?'':'none'
  if (cur) liveDraw(t)
}
function zoom(f,x=site.w/2,y=site.h/2) {
  const k=Math.min(site.base*32,Math.max(site.base*.25,site.k*f))
  site.x+=(x-site.w/2)*(1/site.k-1/k)
  site.y-=(y-site.h/2)*(1/site.k-1/k)
  site.k=k
  repaint()
}
function drawSite() {
  mapSvg.innerHTML='<g id="road"></g><g id="trail"></g><g id="occupancy"></g><g id="vehicle"></g>'
  $('relief').hidden=$('heightNotes').hidden=!elevations.length
  $('evidence').innerHTML=elevations.map(l=>'<p>'+l.height_mm+' mm · '+esc(l.source)+' · '+esc(l.ids.join(', '))+'</p>').join('')
  $('plan').onclick=()=>projection(false)
  $('relief').onclick=()=>projection(true)
  projection(raised)
  $('work').onclick=()=>fit('work')
  if(G.area) $('area').onclick=()=>fit('area')
  $('whole').onclick=()=>fit('all')
  $('closer').onclick=()=>zoom(1.4)
  $('farther').onclick=()=>zoom(1/1.4)
  $('routes').onchange=repaint
  $('overlay').onchange=()=>liveDraw(t)
  mapSvg.onwheel=e=>{
    e.preventDefault()
    const r=mapSvg.getBoundingClientRect()
    zoom(e.deltaY<0?1.2:1/1.2,e.clientX-r.left,e.clientY-r.top)
  }
  let drag
  mapSvg.onpointerdown=e=>{
    mapSvg.setPointerCapture(e.pointerId)
    drag=[site.x,site.y,e.clientX,e.clientY]
  }
  mapSvg.onlostpointercapture=()=>drag=null
  mapSvg.onpointermove=e=>{
    if(drag) {
      site.x=drag[0]-(e.clientX-drag[2])/site.k
      site.y=drag[1]+(e.clientY-drag[3])/site.k
      repaint()
    }
    const rect=mapSvg.getBoundingClientRect()
    $('coord').textContent=[site.x+(e.clientX-rect.left-site.w/2)/site.k,
      site.y-(e.clientY-rect.top-site.h/2)/site.k].map(Math.round).join(', ')+' mm'
  }
  new ResizeObserver(()=>{if(mapSvg.clientWidth && (site.w!==mapSvg.clientWidth || site.h!==mapSvg.clientHeight)) fit(site.view)}).observe(mapSvg)
  fit(G.area && mapSvg.clientWidth>600?'area':'work')
}
function locationAt(e,elapsed) {
  const a=e[2], c=cur.scenario, j=jobs[e[3]-1]
  let ids=G.paths[a] || [a==='wait'||a==='depleted'?'home':'dock']
  let f=c.dock_s?Math.min(1,elapsed/c.dock_s):1
  if (j) {
    const leg=cur.lines.get(j[0]).legs[phases.indexOf(a)]
    ids=G.trips[layout.slots[j[0]][j[1]-1]][a]
    const travel=(distance(leg,j[1])/c.speed_mps+leg.turn_s)*(1+c.margin)
    f=travel?Math.min(1,elapsed/travel):1
  }
  let d=lengthM(ids)*f*1000
  for(let i=1;i<ids.length;i++) {
    const [x,y]=nodes[ids[i-1]], [u,v]=nodes[ids[i]]
    const len=Math.hypot(u-x,v-y)
    if (d<=len || i===ids.length-1)
      return {ids,point:[x+(u-x)*d/len,y+(v-y)*d/len],angle:Math.atan2(y-v,u-x)*180/Math.PI}
    d-=len
  }
  return {ids,point:nodes[ids[0]],angle:0}
}
function vehicle(e) {
  const dead=e[2]==='depleted'
  const move=dead&&ix>0?ev[ix-1]:e
  const {ids,point,angle}=locationAt(move,Math.min(t,move[1])-move[0])
  const [x,y]=project(point)
  $('trail').innerHTML=$('routes').checked&&!dead?path(ids.map(screen),'#1164d2',4):''
  const size=site.k < .021 ? .68 : 1
  const color=dead?'#bc462b':'#165bc2'
  const cargo=move[2]==='drop'?'#ffbf55':move[2]==='refill'?'#9bd6d3':'white'
  return '<g transform="translate('+x+' '+y+') rotate('+angle+') scale('+size+')" data-mm="'+point.join(',')+'">'+
    '<circle r="20" fill="'+color+'" opacity=".14"/>'+box(-16,-12,32,24,color,'white',6)+
    box(-11,-7,13,14,cargo,'none',2)+'<path d="M6 -5L11 0L6 5" fill="none" stroke="white" stroke-width="2.5"/></g>'
}
function occupancy() {
  if(!$('overlay').checked) return ''
  let marks=''
  const small=site.w<540 || site.k<.037
  const compact=site.k<.014
  for (const {id,line,slot} of stations) {
    let [x,y]=screen(id)
    const ls=cur.byLine.get(line), i=floorIndex(ls,2,t)
    const occupied=ls.slice(Math.max(0,i-2),i).filter(v=>v[7]===null||v[7]>t)
    const busy=occupied.find(j=>j[1]===slot)
    const working=occupied.length<2 && slot===1+i%2 && t>=cur.lines.get(line).phase_s
    const state=busy?(busy[4]===null||busy[4]>t?1:2):(working?0:3)
    const color=['#007c76','#b56812','#c24533','#53728a'][state]
    const label=line+'-'+slot+(small?'':'  '+['码垛中','待取满','待补空','就绪'][state])
    const dy=small&&slot===2?-54:-26
    if(!compact) marks+=path([[x,y],[x,y+dy]],color,1.5)+badge(x,y+dy,label,color)
    marks+='<circle cx="'+x+'" cy="'+y+'" r="5" fill="'+color+'" stroke="white"/>'
  }
  for(const [id,label] of Object.entries({dock:'充电桩',empty:'取空盘',drop:'放满盘',home:'等待点'})) {
    const [x,y]=screen(id)
    const dy=id==='drop'?-32:30
    if(!compact) marks+=path([[x,y],[x,y+dy]],'#203e56',1.5)+badge(x,y+dy,label,'#203e56')
    marks+=
      '<circle cx="'+x+'" cy="'+y+'" r="5" fill="#203e56" stroke="white"/>'
  }
  return marks
}
