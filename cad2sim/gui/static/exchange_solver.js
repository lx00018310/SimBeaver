// Standalone event clock. Kept in lockstep with kernel/exchange.py by trace parity tests.
const phases = ['pickup','drop','empty','refill','return']
function distance(leg, slot) {
  return slot === 2 ? (leg.distance_2_m ?? leg.distance_m) : leg.distance_m
}
function simulateExchange(c) {
  const EPS=1e-8, end=c.duration_s
  if (c.lines.reduce((s,l)=>s+end/l.period_s,0)>20000)
    throw Error('单次最多 20,000 托，请缩短时长或调大生产周期')
  const lines=new Map(), events=[], jobs=[], stops=[], queue=[]
  for (const l of c.lines) {
    const cost=[1,2].map(slot=>l.legs.map((leg,i)=>{
      const dt=(distance(leg,slot)/c.speed_mps+leg.turn_s+(i<4?c.transfer_s:0))*(1+c.margin)
      if (!Number.isFinite(dt) || dt<=EPS) throw Error('每段用时必须为有限正数')
      return dt
    }))
    lines.set(l.name,{...l,cost,due:l.phase_s+l.period_s,slot:1,occupied:new Set(),blocked:null})
  }
  // Compare Unicode code points like Python, independent of OS locale.
  const sorted=[...lines.values()].sort((a,b)=>{
    const x=Array.from(a.name),y=Array.from(b.name)
    for(let i=0;i<Math.min(x.length,y.length);i++)
      if(x[i]!==y[i]) return x[i].codePointAt(0)-y[i].codePointAt(0)
    return x.length-y.length
  })
  const nextDue=()=>Math.min(...sorted.map(l=>l.due))
  let now=0,soc=c.initial_pct,dead=soc===0?0:null,docked=false
  function release(l,time) {
    if (l.blocked===null) return
    if (time-l.blocked>EPS) stops.push({line:l.name,start:l.blocked,end:time})
    l.blocked=null
    l.due=time+l.period_s
  }
  function produce() {
    while (true) {
      let t=nextDue()
      if (t>now+EPS) return
      t=Math.min(t,now)
      for (const l of sorted) {
        if (l.due>t+EPS) continue
        const j={id:jobs.length+1,line:l.name,slot:l.slot,ready:t,start:null,
          pickup:null,drop:null,empty:null,refill:null,return:null}
        queue.push(j)
        jobs.push(j)
        l.occupied.add(l.slot)
        l.slot=3-l.slot
        if (l.occupied.has(l.slot)) {
          l.blocked=t
          l.due=Infinity
        } else l.due=t+l.period_s
      }
    }
  }
  function span(action,dt,rate,job=null) {
    let limit=Math.min(end,now+dt)
    if (rate<0 && soc+rate*(limit-now)<=0) {
      limit=Math.min(limit,now+soc/-rate)
      dead=limit
    }
    const after=dead!==null?0:Math.max(0,Math.min(100,soc+rate*(limit-now)))
    if(limit>now) events.push({start:now,end:limit,action,job,from_pct:soc,to_pct:after})
    const complete=limit>=now+dt-EPS
    now=limit
    soc=after
    produce()
    return complete
  }
  const work=-c.drain_pct_min/60, idle=c.idle_pct_min/60
  while (now<end && dead===null) {
    if (queue.length) {
      const first=queue[0]
      const task=lines.get(first.line).cost[first.slot-1].reduce((a,b)=>a+b,0)
      const reserve=-work*(task+c.dock_s), depart=reserve-work*c.dock_s
      if (!docked && soc<=reserve+EPS) {
        span('dock',c.dock_s,work)
        docked=true
        continue
      }
      if (docked && soc<=depart+EPS) {
        if (depart>=100-EPS) throw Error('满电不足以完成离桩、换盘并返回充电桩')
        const charge=c.charge_pct_min/60, taper=c.taper_pct_min/60
        if (soc<c.taper_pct-EPS) span('charge',(c.taper_pct-soc)/charge,charge)
        else span('taper',(100-soc)/taper,taper)
        continue
      }
      if (docked) {
        span('undock',c.dock_s,work)
        docked=false
        continue
      }
      const j=queue.shift(), l=lines.get(j.line)
      j.start=now
      for (let i=0;i<5 && now<end && dead===null;i++) {
        const a=phases[i]
        if (!span(a,l.cost[j.slot-1][i],work,j.id)) break
        j[a]=now
        if (a==='refill') {
          l.occupied.delete(j.slot)
          release(l,now)
        }
      }
      continue
    }
    let delay=Math.min(nextDue(),end)-now
    if (docked) {
      const charge=c.charge_pct_min/60, taper=c.taper_pct_min/60
      if (soc>=100-EPS) span('full',delay,0)
      else if (soc<c.taper_pct-EPS) span('charge',Math.min(delay,(c.taper_pct-soc)/charge),charge)
      else span('taper',Math.min(delay,(100-soc)/taper),taper)
    } else if (soc<=c.trigger_pct+EPS) {
      span('dock',c.dock_s,work)
      docked=true
    } else {
      if (idle) delay=Math.min(delay,(soc-c.trigger_pct)/idle)
      span('wait',delay,-idle)
    }
  }
  if (now<end) span('depleted',end-now,0)
  for (const l of [...sorted].sort((a,b)=>a.blocked-b.blocked)) release(l,end)
  const seconds=Object.fromEntries([...phases,'wait','dock','undock','charge','taper','full','depleted'].map(k=>[k,0]))
  let used=0,charged=0,low=c.initial_pct
  for (const e of events) {
    seconds[e.action]+=e.end-e.start
    low=Math.min(low,e.to_pct)
    used+=Math.max(0,e.from_pct-e.to_pct)
    charged+=Math.max(0,e.to_pct-e.from_pct)
  }
  const waits=jobs.filter(j=>j.start!==null).map(j=>j.start-j.ready)
  const sum=arr=>arr.reduce((a,b)=>a+b,0)
  const delivered=group=>group.filter(j=>j.drop!==null).length
  const stats=Object.fromEntries([...lines].map(([key,l])=>{
    const group=jobs.filter(j=>j.line===key)
    return [key,{produced:group.length,delivered:delivered(group),
      blocked_s:sum(stops.filter(s=>s.line===key).map(s=>s.end-s.start)),
      cycle_s:(sum(l.cost[0])+sum(l.cost[1]))/2}]
  }))
  const kpi={produced:jobs.length,delivered:delivered(jobs),pending:jobs.length-delivered(jobs),
    refilled:jobs.filter(j=>j.refill!==null).length,returned:jobs.filter(j=>j.return!==null).length,
    stops:stops.length,blocked_line_s:sum(Object.values(stats).map(l=>l.blocked_s)),
    end_pct:soc,min_pct:low,depleted_at:dead,max_wait_s:waits.length?Math.max(...waits):null,
    mean_wait_s:waits.length?sum(waits)/waits.length:null,
    consumed_wh:used*c.battery_wh/100,charged_wh:charged*c.battery_wh/100,
    busy_pct:100*sum(phases.map(a=>seconds[a]))/end,seconds,lines:stats}
  return {events,jobs,stops,kpi}
}
