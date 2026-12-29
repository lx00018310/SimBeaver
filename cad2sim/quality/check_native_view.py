"""Measure the actual CAD and animation transforms in a trusted offline native replay."""

import argparse
import json
from pathlib import Path

CHECK = """() => {
  const r=renderer, {layout}=state, f=sample(cursor)
  if(!r.ink || !r.inkMatrix) throw Error('没有 CAD 线稿')
  const {left,top,scale,canvas}=r.ink
  const ctx=canvas.getContext('2d')
  if(!ctx.getImageData(0,0,canvas.width,canvas.height).data.some((x,i)=>i%4===3&&x))
    throw Error('底图空白')
  const rect=r.canvas.getBoundingClientRect(), m=r.inkMatrix
  const sx=rect.width/r.canvas.width, sy=rect.height/r.canvas.height
  if(r.plan && (m.b || m.c || Math.abs(m.a*sx/(m.d*sy)-1)>0.0001 || !(m.a>0)))
    throw Error('俯视投影非等比')
  const items=[...layout.stations,...layout.road_network.nodes,...f.agvs,...(f.cartons||[])]
  const points=items.map(s=>[s.x,s.y]).concat(layout.conveyors.flatMap(c=>[c.start,c.end]))
  for(const s of layout.stations) points.push(...(s.racks||[]))
  for(const cell of f.cells||[]) points.push(cell.point)
  // Inspect the actual first prism (base) for each machine and vehicle on repaint.
  const bases=[]
  let dashed=0
  if(r.plan){
    const g=state.geometry_check, network=layout.road_network
    const nodes=new Map(network.nodes.map(n=>[n.id,n]))
    const expected=network.edges.filter(e=>{
      const a=nodes.get(e.from), b=nodes.get(e.to)
      return (a.x!==b.x || a.y!==b.y) && !g.covered_edges.some(([u,v])=>u===e.from && v===e.to)
    }).length + layout.conveyors.filter(c=>!g.covered_belts.includes(c.id)).length
    const bg=r.bgCtx, stroke=bg.stroke
    bg.stroke=function(...args){
      if(this.getLineDash().length) dashed++
      return stroke.apply(this,args)
    }
    try { r.bgKey=null; paint() } finally { delete bg.stroke }
    if(dashed!==expected) throw Error('待核虚线数量不符 '+dashed+' / '+expected)
  }
  if(!r.plan){
    const original=r.prism, methods=['drawDepalArm','drawRobotArm','drawAgv']
    for(const key of methods){
      const draw=r[key]
      r[key]=function(...args){
        r.prism=function(ctx,x,y,z,w,h,...rest){
          bases.push([x+w/2,y+h/2])
          r.prism=original
          return original.call(r,ctx,x,y,z,w,h,...rest)
        }
        try { return draw.apply(r,args) } finally { r.prism=original }
      }
    }
    try { paint() } finally { for(const key of methods) delete r[key] }
    const targets=layout.stations.filter(s=>['depalletizer','palletizer'].includes(s.kind)).concat(f.agvs)
    const remaining=bases.slice()
    for(const target of targets){
      const [u,v]=r.W([target.x,target.y])
      const i=remaining.findIndex(([x,y])=>Math.hypot(x-u,y-v)<1e-6)
      if(i<0) throw Error('底座或车辆中心偏移 '+target.id)
      remaining.splice(i,1)
    }
    if(remaining.length) throw Error('多余的设备或车辆')
  }
  let max=0
  for(const [x,y] of points){
    const p=m.transformPoint(new DOMPoint((x-left)*scale,(top-y)*scale))
    const [u,v]=r.project(...r.W([x,y]))
    max=Math.max(max,Math.hypot((p.x-u*r.ratio)*sx,(p.y-v*r.ratio)*sy))
  }
  if(!points.length || !(max<=.1)) throw Error('底图与地面坐标不重合 '+max)
  return {plan:!!r.plan,points:points.length,bases:bases.length,dashed,max_pixel_error:max,time:cursor,zoom:r.camera.scale,
    vehicles:f.agvs.map(v=>[v.x,v.y])}
}"""


def verify(path, page_id=None):
    from playwright.sync_api import sync_playwright

    errors = []
    with sync_playwright() as pw:
        opts = (
            {} if Path(pw.chromium.executable_path).exists() else {"channel": "msedge"}
        )
        with pw.chromium.launch(headless=True, **opts) as browser:
            page = browser.new_page(
                offline=True, viewport={"width": 1536, "height": 960}
            )
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda req: errors.append(f"离线页面发起网络请求 {req.url}")
                    if req.url.startswith(("http:", "https:")) else None)
            if __package__:
                from cad2sim.quality.offline_view import open_view
            else:
                from offline_view import open_view
            browser_page = page
            page = open_view(browser_page, path, "html-bundle", page_id)
            page.wait_for_selector("#planView", timeout=12000)
            page.evaluate(
                "()=>{setPlaying(false);cursor=state.trace.replay_s*.25;paint()}"
            )
            views = [page.evaluate(CHECK)]
            page.click("#planView")
            views.append(page.evaluate(CHECK))
            page.click("#plus")
            box = page.locator("#simCanvas").bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            browser_page.mouse.move(x, y)
            browser_page.mouse.down()
            browser_page.mouse.move(x - 51, y + 25)
            browser_page.mouse.up()
            views.append(page.evaluate(CHECK))
            if not views[1]["plan"] or views[2]["zoom"] <= 1:
                errors.append("核图或缩放未生效")
            if any(v[k] != views[0][k] for v in views for k in ("time", "vehicles")):
                errors.append("视角改变了仿真状态")
            page.evaluate("()=>{cursor=state.trace.replay_s*.75;paint()}")
            views.append(page.evaluate(CHECK))
            page.click("#planView")
            views.append(page.evaluate(CHECK))
            if views[-1]["plan"] or any(
                views[-2][k] != views[-1][k] for k in ("time", "vehicles")
            ):
                errors.append("切回立体回放后状态不一致")
            if errors:
                raise ValueError(errors)
            return views


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path)
    print(json.dumps(verify(parser.parse_args().html), ensure_ascii=False))
