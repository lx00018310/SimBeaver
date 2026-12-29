// Form limits come directly from the exchange schema embedded on export.
const parameters={
  duration_s:['统计时长 · 小时',1/3600],speed_mps:['行驶均速 · m/s'],transfer_s:['单次移载 · 秒'],
  dock_s:['单程进出桩 · 秒'],margin:['作业冗余 · %',100],battery_wh:['电池容量 · Wh'],
  initial_pct:['起始电量 · %'],trigger_pct:['回充门限 · %'],drain_pct_min:['作业耗电 · %/分'],
  idle_pct_min:['待机耗电 · %/分'],charge_pct_min:['快充 · %/分'],taper_pct:['慢充起点 · %'],
  taper_pct_min:['慢充 · %/分']
}
const legLabels=['等待 → 取满','取满 → 放满','放满 → 取空','取空 → 补空','补空 → 等待']
let fields=[]
function form(c) {
  fields=[]
  function field(id,object,key,spec,label,scale=1,initial=object[key]) {
    const display=scale===1?initial:+(initial*scale).toPrecision(14)
    fields.push({id,object,key,spec,label,scale,initial,display})
    return '<input type="number" required step="any" id="'+id+'" aria-label="'+esc(label)+'" value="'+
      display+'">'
  }
  const prop=schema.properties, lineSchema=prop.lines.items.properties, legSchema=lineSchema.legs.items.properties
  let general=Object.entries(parameters).map(([k,[label,scale]])=>
    '<label>'+label+field('p_'+k,c,k,prop[k],label,scale)+'</label>').join('')
  let distances=''
  c.lines.forEach((l,i)=>{
    const name=esc(l.name)
    for(const [key,text] of [['period_s','产托周期 · 秒'],['phase_s','启动延后 · 秒']]) {
      general+='<label>'+name+' '+text+field('l'+i+key,l,key,lineSchema[key],l.name+text)+'</label>'
    }
    distances+=l.legs.map((leg,j)=>{
      const prefix='leg'+i+'_'+j+'_'
      const entry=(k,label,def)=>field(prefix+k,leg,k,legSchema[k],l.name+' '+legLabels[j]+' '+label,1,def)
      const measures=layout.slots[l.name].map(id=>lengthM(G.trips[id][phases[j]]))
      return '<tr><td>'+name+'　'+legLabels[j]+'</td><td>'+entry('distance_m','1 位距离')+'</td><td>'+
        entry('distance_2_m','2 位距离',distance(leg,2))+'</td><td>'+measures.map(v=>fmt(v,3)).join(' / ')+
        '</td><td>'+entry('turn_s','转弯')+'</td></tr>'
    }).join('')
  })
  $('general').innerHTML=general
  $('distances').innerHTML=distances
  $('message').textContent=''
}
function readForm() {
  const c=structuredClone(cur.scenario)
  const pairs=new Map([[cur.scenario,c]])
  cur.scenario.lines.forEach((line,i)=>{
    pairs.set(line,c.lines[i])
    line.legs.forEach((leg,j)=>pairs.set(leg,c.lines[i].legs[j]))
  })
  for (const {id,object,key,spec,label,scale,initial,display} of fields) {
    const input=$(id)
    const raw=input.valueAsNumber
    const v=raw===display?initial:raw/scale
    if(!Number.isFinite(v)||v<spec.minimum||v>spec.maximum) {
      input.closest('details').open=true
      input.focus()
      throw Error(label+' 允许范围 '+ +(spec.minimum*scale).toPrecision(5)+' ～ '+spec.maximum*scale)
    }
    pairs.get(object)[key]=v
  }
  for(const l of c.lines) for(const leg of l.legs)
    if (leg.distance_2_m===leg.distance_m) delete leg.distance_2_m
  return c
}
function isMeasured(c) {
  return c.lines.every(l=>l.legs.every((leg,i)=>layout.slots[l.name].every((id,s)=>
    Math.abs(distance(leg,s+1)-lengthM(G.trips[id][phases[i]]))<.00051)))
}
function measured() {
  cur.scenario.lines.forEach((l,i)=>l.legs.forEach((leg,j)=>layout.slots[l.name].forEach((id,s)=>{
    $('leg'+i+'_'+j+'_'+(s?'distance_2_m':'distance_m')).value=lengthM(G.trips[id][phases[j]]).toFixed(3)
  })))
  $('message').textContent='已填入各工位路线长度，转弯及进出桩时长保持不变。点击重新仿真生效。'
  $('pathEdit').open=true
}
function runEdited() {
  try {
    const c=readForm()
    const {kpi,events,jobs}=simulateExchange(c)
    const previous=K
    const delta=(n,k)=>((n-k)>0?'+':'')+fmt(n-k,2)
    D.edited={title:'页面试算 · '+(isMeasured(c)?'按图量距':'自定参数'),run_id:'浏览器本地试算 · 未写入工程',
      audit:{status:'local'},scenario:c,kpi,
      events:events.map(e=>[e.start,e.end,e.action,e.job,e.from_pct,e.to_pct]),
      jobs:jobs.map(j=>[j.line,j.slot,j.ready,j.start,...phases.map(a=>j[a])])}
    comparison()
    selectCase('edited')
    $('editor').open=false
    $('change').textContent='与上次运行相比　送达 '+delta(kpi.delivered,previous.delivered)+' 托　作业率 '+
      delta(kpi.busy_pct,previous.busy_pct)+' 个百分点　最低电量 '+delta(kpi.min_pct,previous.min_pct)+' 个百分点'
    $('heading').scrollIntoView({block:'start'})
  } catch(e) {
    $('message').textContent='未重算 · '+e.message
  }
}
$('measure').onclick=measured
$('calculate').onclick=runEdited
$('reset').onclick=()=>form(cur.scenario)
$('editor').ontoggle=()=>{if($('editor').open) pause()}
$('general').oninput=$('distances').oninput=()=>{$('message').textContent='修改尚未计算，切换工况将重置输入。'}
$('download').onclick=()=>{
  const link=document.createElement('a')
  link.href=URL.createObjectURL(new Blob([JSON.stringify(cur.scenario,null,2)],{type:'application/json'}))
  link.download='自定义工况.json'
  link.click()
  setTimeout(()=>URL.revokeObjectURL(link.href),5000)
}
