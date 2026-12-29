import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class AuditDelivery(unittest.TestCase):
    def test_unembedded_seed_cannot_change_comparison_evidence(self):
        from cad2sim.core import experiments as exp
        from cad2sim.pipeline import Cad2SimHub
        from cad2sim.plugins.outputs.compare_html import deliver_experiment_compare
        from tests.fixtures.baseline_scenarios import build_two_segment_project

        with tempfile.TemporaryDirectory() as td:
            hub = Cad2SimHub(build_two_segment_project(Path(td) / "compare"))
            eid = exp.create_experiment(hub, seeds=[1, 2])["experiment_id"]
            exp.run_experiment_queue(hub, eid, max_workers=1)
            published = deliver_experiment_compare(hub, eid)
            path = Path(published["html_path"])
            original = path.read_bytes()
            ledger = hub.ws.load_deliveries()
            state = exp.load_experiment_state(hub.ws, eid)
            second = next(aid for aid, row in state["attempts"].items() if row["seed"] == 2)
            diag = exp.experiment_dir(hub.ws, eid) / "candidates" / "attempts" / f"{second}.diag.json"
            diag.write_text("{}", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "摘要不匹配"):
                deliver_experiment_compare(hub, eid)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(hub.ws.load_deliveries(), ledger)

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
