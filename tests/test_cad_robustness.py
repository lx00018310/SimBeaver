"""Regression tests for PLAN-6 Track A: CAD parsing & recognition robustness."""

from __future__ import annotations

import json
import math
import subprocess
import unittest
from pathlib import Path

from cad2sim.plugins.inputs.cad_dxf import (
    build_road_network,
    compile_cad,
    normalize_cad_text,
    read_cad,
    roads,
)
from cad2sim.plugins.inputs.recognition import (
    block_sizes,
    match_template,
    match_template_detailed,
    recognize,
    template_for,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "cad_edge_cases"
DWG_MJS = REPO_ROOT / "cad2sim" / "plugins" / "inputs" / "dwg.mjs"


class TestCadRobustness(unittest.TestCase):
    def test_01_bulge_curve_dxf_and_dwg_parity(self):
        """Case 1: LWPOLYLINE with bulge arcs must be discretized smoothly in both DXF and DWG."""
        dxf_path = FIXTURES / "01_bulge_curve.dxf"
        raw = read_cad(dxf_path)
        compiled = compile_cad(dxf_path, raw, {})
        # Semicircle (R=1000 -> pi*1000 ~= 3141.6 mm) + 3000 mm straight -> ~6141.6 mm total
        lane_ent = next(e for e in compiled["cad"]["entities"] if e["layer"] == "AGV_LANE")
        self.assertGreater(len(lane_ent["points"]), 20)
        dxf_len = sum(math.dist(a, b) for a, b in zip(lane_ent["points"], lane_ent["points"][1:]))
        self.assertAlmostEqual(dxf_len, math.pi * 1000.0 + 3000.0, delta=15.0)

        # Verify dwg.mjs convertDatabase produces consistent arc length for identical bulge input
        node_code = f"""
        import {{ convertDatabase }} from {json.dumps(DWG_MJS.as_uri())};
        const db = {{
          header: {{ INSUNITS: 4 }},
          tables: {{ BLOCK_RECORD: {{ entries: [] }} }},
          entities: [{{
            handle: '1A', type: 'LWPOLYLINE', layer: 'AGV_LANE', colorIndex: 7, flag: 0,
            vertices: [
              {{ x: 0, y: 0, bulge: 1.0 }},
              {{ x: 2000, y: 0, bulge: 0.0 }},
              {{ x: 5000, y: 0, bulge: 0.0 }},
            ],
          }}],
        }};
        console.log(JSON.stringify(convertDatabase(db)));
        """
        proc = subprocess.run(["node", "--input-type=module", "-e", node_code], capture_output=True, text=True, check=True)
        dwg_data = json.loads(proc.stdout)
        dwg_pts = dwg_data["entities"][0]["points"]
        self.assertGreater(len(dwg_pts), 20)
        dwg_len = sum(math.dist(a, b) for a, b in zip(dwg_pts, dwg_pts[1:]))
        self.assertAlmostEqual(dwg_len, math.pi * 1000.0 + 3000.0, delta=15.0)

    def test_02_nested_offset_block_basepoint_and_texts(self):
        """Case 2: Non-zero basePoint, 37-deg rotation, 3-level nesting, ATTRIB & nested TEXT."""
        dxf_path = FIXTURES / "02_nested_offset_block.dxf"
        raw = read_cad(dxf_path)
        compiled = compile_cad(dxf_path, raw, {})
        ins = next(e for e in compiled["cad"]["entities"] if e["type"] == "INSERT")
        self.assertIn("码垛机-A1", ins.get("attributes", []))
        self.assertTrue(any("码垛机内嵌字" in t for t in ins.get("attributes", [])))
        self.assertTrue(ins.get("nested_texts"))
        # Recognition should infer palletizer from block attributes/nested text
        self.assertEqual(ins["role"], "palletizer")

        # Verify dwg.mjs blockBox deducts non-zero basePoint and extracts nested texts
        node_code = f"""
        import {{ convertDatabase }} from {json.dumps(DWG_MJS.as_uri())};
        const db = {{
          header: {{ INSUNITS: 4 }},
          tables: {{
            BLOCK_RECORD: {{
              entries: [
                {{
                  name: 'INNER_UNIT',
                  basePoint: {{ x: 100, y: 50 }},
                  entities: [
                    {{ type: 'LWPOLYLINE', flag: 1, vertices: [{{x:100,y:50}},{{x:500,y:50}},{{x:500,y:350}},{{x:100,y:350}}] }},
                    {{ type: 'TEXT', layer: '0', text: '码垛机内嵌字', insertionPoint: {{ x: 300, y: 200 }} }},
                  ],
                }},
                {{
                  name: 'OUTER_UNIT',
                  basePoint: {{ x: 500, y: 500 }},
                  entities: [
                    {{ type: 'LWPOLYLINE', flag: 1, vertices: [{{x:500,y:500}},{{x:1700,y:500}},{{x:1700,y:1300}},{{x:500,y:1300}}] }},
                    {{ type: 'INSERT', name: 'INNER_UNIT', insertionPoint: {{ x: 500, y: 500 }}, rotation: 0, xScale: 1, yScale: 1 }},
                  ],
                }},
              ],
            }},
          }},
          entities: [{{
            handle: '2A', type: 'INSERT', name: 'OUTER_UNIT', layer: 'EQUIP',
            insertionPoint: {{ x: 5000, y: 3000 }}, rotation: 0, xScale: 1, yScale: 1,
            attribs: [{{ text: {{ text: '码垛机-A1' }} }}],
          }}],
        }};
        console.log(JSON.stringify(convertDatabase(db)));
        """
        proc = subprocess.run(["node", "--input-type=module", "-e", node_code], capture_output=True, text=True, check=True)
        dwg_ent = json.loads(proc.stdout)["entities"][0]
        xs = [p[0] for p in dwg_ent["points"]]
        ys = [p[1] for p in dwg_ent["points"]]
        # Because basePoint (500,500) is deducted, box starts at insertionPoint (5000,3000), not (5500,3500)
        self.assertAlmostEqual(min(xs), 5000.0, places=3)
        self.assertAlmostEqual(min(ys), 3000.0, places=3)
        self.assertAlmostEqual(max(xs), 6200.0, places=3)
        self.assertAlmostEqual(max(ys), 3800.0, places=3)
        self.assertEqual(dwg_ent["local_size"], [1200, 800])
        self.assertIn("码垛机-A1", dwg_ent["attributes"])
        self.assertIn("码垛机内嵌字", dwg_ent["attributes"])

    def test_03_micro_gap_roads_snap_and_topology_diagnostics(self):
        """Case 3: 2mm/3mm micro-gaps snap cleanly; 8mm & 30mm gaps, isolated segment, and crossing reported."""
        dxf_path = FIXTURES / "03_micro_gap_roads.dxf"
        raw = read_cad(dxf_path)
        compiled = compile_cad(dxf_path, raw, {"road_snap_mm": 5.0})
        diag = compiled["cad"]["topology_diagnostics"]
        # 2mm gap at (5000,0)-(5002,0) must be snapped and logged
        self.assertTrue(len(diag["snaps"]) >= 2)
        self.assertTrue(all(s["distance_mm"] <= 5.0 for s in diag["snaps"]))
        # 8mm and 30mm gaps must appear in dangling_gaps
        gaps = sorted(g["gap_mm"] for g in diag["dangling_gaps"])
        self.assertTrue(any(7.0 <= g <= 9.0 for g in gaps), f"Expected ~8mm gap in {gaps}")
        self.assertTrue(any(29.0 <= g <= 31.0 for g in gaps), f"Expected ~30mm gap in {gaps}")
        # Isolated segment at (30000,30000) must be reported
        self.assertGreaterEqual(len(diag["isolated_components"]), 1)
        # Unsplit crossing at (2500, 2000) must be reported
        self.assertTrue(
            any(abs(c["point"][0] - 2500.0) < 5.0 and abs(c["point"][1] - 2000.0) < 5.0 for c in diag["unsplit_crossings"])
        )

        # Raising snap_mm to 10.0 should heal the 8mm gap too, leaving only the 30mm gap
        compiled_10 = compile_cad(dxf_path, raw, {"road_snap_mm": 10.0})
        gaps_10 = [g["gap_mm"] for g in compiled_10["cad"]["topology_diagnostics"]["dangling_gaps"]]
        self.assertFalse(any(7.0 <= g <= 9.0 for g in gaps_10))
        self.assertTrue(any(29.0 <= g <= 31.0 for g in gaps_10))

        # Exact clean segments must produce zero coordinate shift and zero snaps
        clean = build_road_network([((0.0, 0.0), (1000.0, 0.0), True), ((1000.0, 0.0), (2000.0, 0.0), True)], snap_mm=5.0)
        self.assertEqual(clean["topology_diagnostics"]["snaps"], [])
        self.assertEqual(len(clean["road_network"]["nodes"]), 3)
        self.assertEqual(len(clean["road_network"]["edges"]), 2)
        # Backward-compatible roads() signature still works
        self.assertEqual(set(roads([((0, 0), (1000, 0), False)]).keys()), {"nodes", "edges"})

    def test_04_long_equipment_bbox_distance_and_leader_priority(self):
        """Case 4: Near-edge label hits long narrow block; LEADER arrow overrides closer decoy block."""
        dxf_path = FIXTURES / "04_long_conveyor_leader.dxf"
        raw = read_cad(dxf_path)
        compiled = compile_cad(dxf_path, raw, {})
        cands = {c["key"]: c for c in compiled["cad"]["candidates"]}
        # LONG_RACK (12000x800) should be recognized as 'shelf' via near-edge label '货架A'
        self.assertIn("block:LONG_RACK", cands)
        self.assertEqual(cands["block:LONG_RACK"]["role"], "shelf")
        # UNIT_BOX: LEADER arrow points to the FIRST UNIT_BOX (at x=15000..16500), even though text is closer to x=18000
        self.assertIn("block:UNIT_BOX", cands)
        self.assertEqual(cands["block:UNIT_BOX"]["role"], "palletizer")
        self.assertTrue(any("引线箭头" in ev for ev in cands["block:UNIT_BOX"]["evidence"]))

    def test_05_rotation_invariant_and_tolerance_template_matching(self):
        """Case 5: 37-deg rotated plant + 15mm size delta still matches reference template."""
        ref_path = FIXTURES / "05_plant_ref.dxf"
        rot_path = FIXTURES / "05_rotated_plant.dxf"
        ref_compiled = compile_cad(ref_path, read_cad(ref_path), {"mapping": {"block:PAL_STATION": "palletizer"}})
        tpl = template_for(ref_compiled["cad"], {"block:PAL_STATION": "palletizer"})
        self.assertEqual(tpl["sizes_mm"]["block:PAL_STATION"], [[1500, 2000]])

        rot_compiled = compile_cad(rot_path, read_cad(rot_path), {"template": tpl})
        self.assertEqual(rot_compiled["cad"]["template_matches"].get("block:PAL_STATION"), "palletizer")
        dev = rot_compiled["cad"]["template_match_deviations"]["block:PAL_STATION"]
        self.assertAlmostEqual(dev["max_abs_err_mm"], 15.0, delta=1.5)
        self.assertLessEqual(dev["max_rel_err"], 0.03)

        # Negative test: > 30 mm delta should NOT match
        oversized = [
            {
                "id": "x1",
                "type": "INSERT",
                "name": "PAL_STATION",
                "layer": "EQUIP",
                "local_size": [2100.0, 1500.0],
                "points": [[0, 0], [2100, 0], [2100, 1500], [0, 1500], [0, 0]],
            }
        ]
        self.assertEqual(match_template(tpl, oversized), {})

    def test_06_wrong_insunits_warning_and_controlled_override(self):
        """Case 6: INSUNITS=1 drawn in mm triggers unit_sanity_warning; conflict fails without reason, succeeds with reason."""
        dxf_path = FIXTURES / "06_wrong_insunits.dxf"
        raw = read_cad(dxf_path)
        # Without override: uses declared INSUNITS=1 (25.4 mm), span = 2,540 m -> emits unit_sanity_warning
        compiled_warn = compile_cad(dxf_path, raw, {})
        warning = compiled_warn["cad"].get("unit_sanity_warning")
        self.assertIsNotNone(warning)
        self.assertGreater(warning["span_m"], 2000.0)
        self.assertEqual(warning["suggested_unit_mm"], 1.0)

        # Specifying unit_mm=1 without unit_override_reason still raises ValueError
        with self.assertRaises(ValueError):
            compile_cad(dxf_path, raw, {"unit_mm": 1})

        # Specifying unit_mm=1 WITH unit_override_reason succeeds and logs audit record
        compiled_ok = compile_cad(
            dxf_path,
            raw,
            {"unit_mm": 1, "unit_override_reason": "原图按毫米绘制但 INSUNITS 误标为英寸"},
        )
        self.assertEqual(compiled_ok["cad"]["unit_mm"], 1)
        self.assertEqual(compiled_ok["cad"]["unit_override"]["declared_mm"], 25.4)
        self.assertEqual(compiled_ok["cad"]["unit_override"]["applied_mm"], 1)
        self.assertIsNone(compiled_ok["cad"].get("unit_sanity_warning"))

    def test_07_mtext_and_text_escape_normalization(self):
        """Case 7: AutoCAD format codes (\\P, \\f...;, %%C/D/P, \\U+XXXX) normalized consistently."""
        cleaned = normalize_cad_text(r"{\fSimSun|b0|i0;\H2.5x;码垛机\P直径%%C120 角度90%%D 公差%%P2 \U+7801\U+579B}")
        self.assertIn("码垛机", cleaned)
        self.assertIn("直径Ø120", cleaned)
        self.assertIn("角度90°", cleaned)
        self.assertIn("公差±2", cleaned)
        self.assertIn("码垛", cleaned)
        self.assertNotIn("\\fSimSun", cleaned)
        self.assertNotIn("%%C", cleaned)

        dxf_path = FIXTURES / "07_mtext_escapes.dxf"
        compiled = compile_cad(dxf_path, read_cad(dxf_path), {})
        texts = compiled["cad"]["texts"]
        self.assertTrue(any("Ø120" in t and "°" in t and "±2" in t for t in texts), texts)
        self.assertTrue(any("拆垛机 Ø80 上料口" in t for t in texts), texts)

    def test_08_ambiguity_guard_preserved(self):
        """Ambiguous label equidistant between two blocks must still be flagged as conflict."""
        entities = [
            {
                "id": "b1",
                "type": "INSERT",
                "name": "BLK_A",
                "layer": "EQ",
                "role": "",
                "points": [[0, 0], [1000, 0], [1000, 1000], [0, 1000], [0, 0]],
            },
            {
                "id": "b2",
                "type": "INSERT",
                "name": "BLK_B",
                "layer": "EQ",
                "role": "",
                "points": [[1200, 0], [2200, 0], [2200, 1000], [1200, 1000], [1200, 0]],
            },
            {
                "id": "t1",
                "type": "TEXT",
                "layer": "ANNO",
                "role": "",
                "text": "码垛机",
                "points": [[1100, 500]],
            },
        ]
        cands = {c["key"]: c for c in recognize(entities, {})}
        self.assertEqual(cands["block:BLK_A"]["status"], "conflict")
        self.assertEqual(cands["block:BLK_B"]["status"], "conflict")


if __name__ == "__main__":
    unittest.main()
