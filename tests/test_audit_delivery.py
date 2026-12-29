import shutil
import subprocess
import unittest
from pathlib import Path


class AuditDelivery(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node required for offline replay")
    def test_compare_diagnosis_and_frames(self):
        static = Path(__file__).resolve().parents[1] / "cad2sim" / "gui" / "static"
        source = (static / "compare_25d.html").read_text(encoding="utf8")
        renderer = (static / "generic_25d.js").read_text(encoding="utf8")
        js = renderer[renderer.index("function replayStations"):]
        js += source[source.index("const esc ="):source.index("function clockStr")]
        js += source[source.index("function upper("):source.index("function collectEventTimes")]
        js += source[source.index("function renderDrilldown"):source.index("// Init controls")]
        js += """
const assert = require('node:assert/strict');
const nodes = {}, $ = key => nodes[key] ??= {insertAdjacentHTML(_, val) { this.innerHTML += val; }};
const cmp = {baseline_candidate_id:'base'}, rowsById = new Map();
const DATA = {diagnoses:{x:{findings:[{controlled_experiment:'保持产量',candidate_cause:'候选原因',
  raw_evidence:{source_ref:'run:<one>'}}], drilldown:{lanes:[{lane_label:'L1'}], batches:[{batch:2}]}},
  base:{drilldown:{batches:[{batch:1,elapsed_s:777},{batch:2,elapsed_s:444}]}}}};
renderDrilldown('x');
for (const label of ['保持产量','候选原因','run:&#60;one&#62;']) assert.ok(nodes.findingsWrap.innerHTML.includes(label));
assert.match(nodes.batchCompareWrap.innerHTML,/444/);
assert.doesNotMatch(nodes.batchCompareWrap.innerHTML,/777/);
assert.match(nodes.batchCompareWrap.innerHTML,/L1/);
renderDrilldown('missing');
assert.doesNotMatch(nodes.batchCompareWrap.innerHTML,/L1/);
const frame = buildTimeline({layout:{road_network:{nodes:[]},vision_portals:[{x:0,y:0,id:'vp'}]},
  params:{physical:{item_pitch_m:1}}, trace:{topology:{mode:'conveyor',routes:[{steps:[[0,10,[0,0],[20,0]]],travel:10}]},
  movements:[[0,10,10,0,0,0,0,10]],dispatch:{feed:[],loading_dock_boxes:[0],shipping:{
  trucks:[{start:1,end:6,lane:0,target:2,order_id:'a'}]}}}});
assert.equal(frame(2).trucks[0].id,'a');
assert.equal(frame(2).vision_active.vp,true);
assert.equal(frame(6).trucks[0],null);
assert.equal(frame(11).vision_active.vp,false);
"""
        result = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf8")
        self.assertEqual(result.returncode, 0, result.stderr)
