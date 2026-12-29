import tempfile
import unittest
from pathlib import Path

from cad2sim.core.project_manager import ProjectManager
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import build_two_segment_project


class AgentWorkflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pid = "输送试验"
        build_two_segment_project(self.root / self.pid)
        self.pm = ProjectManager(self.root)
        self.cat = ToolCatalog()
        self.hub = self.pm.get_hub(self.pid)
        self.rev = self.ok("get_context")["confirmed_revision"]

    def call(self, tool, **args):
        return self.cat.call_tool(tool, dict(project_id=self.pid, **args), {"pm": self.pm})

    def ok(self, tool, **args):
        result = self.call(tool, **args)
        self.assertEqual(result["status"], "ok", result)
        return result["data"]

    def edit(self, op, old, new, req, **args):
        return self.ok(
            "change_propose",
            request_id=req,
            base_revision=self.rev,
            changes=[
                {
                    "op": "set",
                    "target": "operation:" + op,
                    "field": "seconds",
                    "unit": "s",
                    "old": old,
                    "value": new,
                }
            ],
            **args,
        )

    def test_continue_drafts(self):
        a = self.edit("扫码", 2, 4, "round1")
        self.cat = ToolCatalog()
        self.assertEqual(self.ok("get_context")["change_drafts"][0]["draft_id"], a["draft_id"])
        b = self.edit("扫码", 4, 5, "round2", parent_draft_id=a["draft_id"])
        c = self.edit("称重", 3, 2, "round3", parent_draft_id=b["draft_id"])
        unchanged = self.edit("扫码", 5, 5, "no-op", parent_draft_id=c["draft_id"])
        self.assertEqual(unchanged["diff"], c["diff"])
        self.assertEqual(unchanged["round_diff"], [])
        self.assertTrue(self.edit("扫码", 5, 5, "no-op", parent_draft_id=c["draft_id"])["idempotent_replay"])
        self.assertEqual(len(c["diff"]), 3)
        self.assertEqual(len(c["round_diff"]), 1)
        self.assertEqual(self.hub.simulate()["duration_s"], 42.5)
        initial = self.hub.ws.load_revision_snapshot(self.rev)
        self.ok("confirm_change", draft_id=b["draft_id"])
        self.assertEqual(self.hub.ws.load_revision_snapshot(self.rev), initial)
        self.assertEqual(self.hub.simulate()["duration_s"], 45.5)
        self.assertEqual(self.call("confirm_change", draft_id=c["draft_id"])["status"], "conflict")
        self.assertFalse(self.ok("get_context")["change_drafts"])

    def test_profile_invalidates_preview(self):
        a = self.edit("扫码", 2, 4, "round1")
        self.hub.ws.save_profile("baseline", {"physical": {"item_pitch_m": 0.55}})
        self.assertEqual(self.call("confirm_change", draft_id=a["draft_id"])["status"], "conflict")
        self.assertEqual(self.ok("get_context")["confirmed_revision"], self.rev)
        item = {"op": "set", "target": "params.physical", "field": "item_pitch_m", "unit": "m", "value": 0.7}
        self.assertEqual(
            self.call("change_propose", base_revision=self.rev, changes=[item], request_id="profile")[
                "status"
            ],
            "conflict",
        )

    def test_audit_frozen_run(self):
        from cad2sim.quality.audit import audit_trace

        run = self.hub.simulate()["run_id"]
        proposal = self.edit("扫码", 2, 3, "new")
        self.ok("confirm_change", draft_id=proposal["draft_id"])
        report = self.ok("audit_run", run_id=run)
        self.assertEqual(report["summary"]["overall_status"], "pass", report)
        self.assertEqual(report["model_revision"], self.rev)
        self.assertNotEqual(self.call("audit_run", run_id=run, events=[])["status"], "ok")
        trace = self.hub.ws.load_run_trace(run)
        trace["frames"][1]["delivered"] += 1
        trace["topology"]["routes"][0]["steps"].pop()
        trace["movements"][0][7] = None
        bad = audit_trace(trace)
        failures = {c["check_id"] for c in bad["checks"] if c["status"] == "fail"}
        self.assertTrue({"Q08.replay_consistency", "Q04.route_execution", "Q06.order_balance"} <= failures)

    def test_capacity_and_missed_handover(self):
        from cad2sim.quality.audit import audit_trace

        rid = self.hub.simulate()["run_id"]
        tr = self.hub.ws.load_run_trace(rid)
        tr["movements"][1][0] = tr["movements"][0][0]
        tr["movements"][1][7] = tr["movements"][0][7]
        checks = {r["check_id"]: r for r in audit_trace(tr)["checks"]}
        self.assertEqual(checks["Q05.station_capacity"]["status"], "fail")
        self.assertIn("object_id", checks["Q05.station_capacity"]["first_violation"])

    def test_recipe_lifecycle(self):
        rid = self.hub.simulate()["run_id"]
        recipe = {
            "recipe_id": "my_audit",
            "title_zh": "我的订单复核",
            "max_iterations": 3,
            "parameters": {"rid": {"type": "string", "required": True}},
            "steps": [
                {"step_id": "audit", "tool_id": "audit_run", "args": {"run_id": "${params.rid}"}},
                {
                    "step_id": "events",
                    "tool_id": "get_events",
                    "args": {"run_id": "${steps.audit.data.run_id}"},
                },
            ],
            "outputs": ["steps.audit.data.summary.overall_status"],
        }
        params = {"rid": rid}
        rev = self.ok("project_recipes")["catalog_revision"]
        for version in ("1.0.0", "1.1.0"):
            recipe["version"] = version
            saved = self.ok("save_recipe", recipe=recipe, catalog_revision=rev)
            self.assertNotEqual(self.call("save_recipe", recipe=recipe, catalog_revision=rev)["status"], "ok")
            rev = saved["catalog_revision"]
            args = {
                "recipe_id": "my_audit",
                "version": version,
                "activate": True,
                "review_note": "复核通过",
                "catalog_revision": rev,
            }
            self.assertNotEqual(self.call("review_recipe", params={"rid": "missing"}, **args)["status"], "ok")
            self.assertNotEqual(
                self.call("run_recipe", recipe_id="my_audit", version=version, params=params)["status"], "ok"
            )
            rev = self.ok("review_recipe", params=params, **args)["catalog_revision"]
        self.cat = ToolCatalog()
        self.assertEqual(self.ok("run_recipe", recipe_id="my_audit", params=params)["version"], "1.1.0")
        self.assertEqual(
            self.ok("run_recipe", recipe_id="my_audit", version="1.0.0", params=params)["version"], "1.0.0"
        )
        self.ok(
            "review_recipe",
            recipe_id="my_audit",
            version="1.0.0",
            params=params,
            activate=True,
            review_note="回退",
            catalog_revision=rev,
        )
        self.assertEqual(self.ok("project_recipes")["active"]["my_audit"], "1.0.0")
        self.assertEqual(len(self.hub.ws.list_runs()), 1)
        self.ok(
            "disable_recipe",
            recipe_id="my_audit",
            review_note="取消启用",
            catalog_revision=self.ok("project_recipes")["catalog_revision"],
        )
        for kwargs in ({}, {"version": "1.1.0"}):
            self.assertNotEqual(
                self.call("run_recipe", recipe_id="my_audit", params=params, **kwargs)["status"], "ok"
            )
        self.pm.create_project("other")
        self.assertFalse(
            self.cat.call_tool("project_recipes", {"project_id": "other"}, {"pm": self.pm})["data"][
                "versions"
            ]
        )

    def test_reject_recipe(self):
        for tool, args in [
            ("run_recipe", {}),
            ("confirm_change", {"draft_id": "xxx"}),
            ("get_context", {"project_id": "wrong"}),
            ("get_events", {"run_id": "${steps.next.data.rid}"}),
        ]:
            recipe = {
                "recipe_id": "bad",
                "version": "1.0.0",
                "title_zh": "越权",
                "max_iterations": 2,
                "parameters": {},
                "steps": [{"step_id": "s", "tool_id": tool, "args": args}],
            }
            result = self.call(
                "save_recipe", recipe=recipe, catalog_revision=self.ok("project_recipes")["catalog_revision"]
            )
            self.assertNotEqual(result["status"], "ok")
        self.assertFalse(self.ok("project_recipes")["versions"])

    def test_extract_no_values(self):
        calls = [
            {"name": "audit_run", "arguments": {"run_id": "private-run"}},
            {"name": "get_events", "arguments": {"run_id": "private-run", "order_id": "private-order"}},
        ]
        recipe = self.ok("extract_recipe", recipe_id="new_audit", version="1.0.0", calls=calls)
        self.assertEqual(set(recipe["parameters"]), {"run_id", "order_id"})
        self.assertNotIn("private-", str(recipe))
        self.assertNotIn("new_audit", self.ok("project_recipes")["active"])

    def test_extract_prior_check_output(self):
        result = {"status": "ok", "data": {"checks": [{"status": "fail", "reason": "private-value"}]}}
        for report, rid, bind in [(result, "private-run", True), (result["data"], "private-run", True),
                                  ({"checks": []}, "private-run", False), (result, "private-other", False)]:
            calls = [
                {"name": "audit_run", "arguments": {"run_id": "private-run"}, "result": result},
                {"name": "inspect_issue", "arguments": {"run_id": rid, "checks_report": report}},
            ]
            recipe = self.ok("extract_recipe", recipe_id="flow", version="1.0.0", calls=calls)
            ref = recipe["steps"][1]["args"]["checks_report"]
            self.assertEqual(ref, "${steps.step1.data}" if bind else "${params.checks_report}")
            self.assertNotIn("private-", str(recipe))

    def fork_project(self):
        import ezdxf

        doc = ezdxf.new("R2010")
        doc.header["$INSUNITS"] = 4
        for a, b in [
            ((0, 0), (1000, 0)),
            ((1000, 0), (2000, 1000)),
            ((2000, 1000), (3000, 0)),
            ((1000, 0), (2000, -1000)),
            ((2000, -1000), (3000, 0)),
            ((3000, 0), (4000, 0)),
        ]:
            doc.modelspace().add_line(a, b, dxfattribs={"layer": "CONVEYOR"})
        doc.saveas(self.root / "fork.dxf")
        self.pid = "fork"
        self.pm.create_project("fork", project_id=self.pid)
        self.pm.upload_source(self.pid, "fork.dxf", (self.root / "fork.dxf").read_bytes())
        self.ok("parse_sources")
        return doc

    def test_branch_merge(self):
        doc = self.fork_project()
        first = self.ok("plan_routes")
        self.assertEqual(len(first["candidates"]), 2, first)
        self.assertEqual([i["code"] for i in first["issues"]], ["assign_sku_paths"])
        bindings = [{"via": [r["segments"][1]], "skus": [k]} for r, k in zip(first["candidates"], "AB")]
        patch = self.ok("plan_routes", bindings=bindings)["patch"]
        patch["params"] = {
            "shift_hours": 1,
            "physical": {"conveyor_speed_mps": 1, "item_pitch_m": 0.5},
            "demand": {
                "target_pick_boxes": 10,
                "orders": [
                    {"order_id": "o1", "sku": "A", "boxes": 6},
                    {"order_id": "o2", "sku": "B", "boxes": 4},
                ],
            },
        }
        segs = first["candidates"][0]["segments"]
        patch["rules"]["operations"] = [
            {"name": "扫码", "after": segs[1], "seconds": 2, "parallel": 2},
            {"name": "称重", "after": segs[-1], "seconds": 3, "parallel": 1},
        ]
        draft = self.ok("propose_design", patch=patch)
        self.assertTrue(draft["ready"], draft["questions"])
        self.ok("confirm_design", revision=draft["revision"])
        run = self.ok("run_simulation")
        audit = self.ok("audit_run", run_id=run["run_id"])
        self.assertEqual(audit["summary"]["overall_status"], "pass", audit)
        replay = self.ok("run_checks", run_id=run["run_id"], order_id="o1", replay_consistency={})
        self.assertEqual(replay["summary"]["overall_status"], "pass", replay)
        delivery = self.ok("deliver_run", run_id=run["run_id"], output_format="html-bundle")
        self.assertTrue(Path(delivery["delivery"]["html_path"]).is_file())
        doc.modelspace().add_line((4000, 0), (5000, 0), dxfattribs={"layer": "CONVEYOR"})
        doc.saveas(self.root / "fork.dxf")
        self.pm.upload_source(self.pid, "fork.dxf", (self.root / "fork.dxf").read_bytes())
        self.assertNotEqual(self.call("propose_design", patch=patch)["status"], "ok")

    def test_decisions(self):
        from cad2sim.core.network import plan_network

        def plan(lines, **kwargs):
            belts = [{"id": k, "start": list(a), "end": list(b)} for k, (a, b) in zip("abc", lines)]
            return plan_network({"unit_m": 0.001, "conveyors": belts}, {}, **kwargs)

        a = ((0, 0), (2000, 0))
        b = ((1000, -1000), (1000, 0))
        tee = plan([a, b])
        k = tee["junctions"][0]["id"]
        result = plan([a, b], decisions={k: "join"}, bindings=[{"via": [s], "skus": [s]} for s in "ab"])
        self.assertIn("ambiguous_or_missing_path", [i["code"] for i in result["issues"]])
        result = plan(
            [a, b], decisions={k: "join"}, bindings=[{"via": [s], "skus": [s]} for s in ("a~1", "b")]
        )
        self.assertTrue(result["ready"], result)
        self.assertEqual(len(result["conveyors"]), 3)
        cross = [a, (b[0], (1000, 1000))]
        key = plan(cross)["junctions"][0]["id"]
        opts = {"decisions": {key: "separate"}, "bindings": [{"via": [s], "skus": [s]} for s in "ab"]}
        self.assertFalse(plan(cross, **opts)["ready"])
        self.assertTrue(plan(cross, independent_lines=True, **opts)["ready"])
        self.assertFalse(plan([a, (a[1], a[0])])["ready"])
        self.assertFalse(plan([a, ((3000, 0), a[1])])["ready"])
        self.assertFalse(plan([a, ((2010, 0), (3000, 0))])["ready"])
        self.assertFalse(plan([a, a], independent_lines=True)["ready"])

    def test_compile_clauses(self):
        result = self.ok(
            "compile_process",
            text="连续输送10箱，运行60分钟，线速60米/分钟，箱距500毫米，"
            "第1段后扫码2秒，2个工位并行，扫码在第5秒到第9秒停机，第2段后称重3000毫秒，出口人工抽检",
        )
        self.assertFalse(result["ready"])
        self.assertNotEqual(self.call("confirm_design", revision=result["revision"])["status"], "ok")
        self.cat = ToolCatalog()
        self.assertIn("出口人工抽检", str(self.ok("get_context")["design_draft"]["questions"]))
        self.assertFalse(self.ok("propose_design", patch={})["ready"])
        result = self.ok(
            "compile_process",
            base_revision=result["revision"],
            resolutions={"出口人工抽检": {"operation": {"name": "抽检", "after": 2, "seconds": 1}}},
        )
        self.assertTrue(result["ready"], result["questions"])
        self.assertEqual(result["summary"]["params"]["physical"]["conveyor_speed_mps"], 1)
        ops = result["summary"]["rules"]["operations"]
        self.assertEqual(ops[0]["pauses"], [[5, 9]])
        self.assertEqual(ops[0]["parallel"], 2)
        self.assertEqual(ops[1]["seconds"], 3)
        self.ok("confirm_design", revision=result["revision"])
        run = self.ok("run_simulation")
        report = self.ok("audit_run", run_id=run["run_id"])
        self.assertEqual(report["summary"]["overall_status"], "pass", report)
        self.assertNotEqual(
            self.call("compile_process", base_revision="stale", text="扫码改为1秒")["status"], "ok"
        )

    def test_unknown_conflicting_clause(self):
        bad = self.ok("compile_process", text="扫码改为4秒，扫码改为5秒，运行1小时并返工")
        self.assertFalse(bad["ready"])
        self.assertEqual(len([r for r in bad["intent"] if r.get("question")]), 2)
        self.assertFalse(self.ok("compile_process", text="箱距0.6米")["ready"])
        revised = self.ok(
            "compile_process",
            resolutions={"运行1小时并返工": {"exclude_reason": "用户取消返工要求，沿用原班次"}},
        )
        self.assertFalse(revised["ready"])
        revised = self.ok("compile_process", resolutions={"扫码改为5秒": {"equivalent": "扫码改为5秒"}})
        self.assertTrue(revised["ready"], revised["questions"])
        self.assertEqual(revised["summary"]["rules"]["operations"][0]["seconds"], 5)

    def test_compile_fork(self):
        self.fork_project()
        r = self.ok(
            "compile_process",
            text="按SKU分流，运行3600秒，订单O1 SKU A 6箱，订单O2 SKU B 4箱，输送速度1米/秒，箱距50厘米",
        )
        self.assertFalse(r["ready"])
        a, b = r["routes"]["candidates"]
        result = self.ok(
            "compile_process",
            text=f"SKU A 走{a['route_id']}，SKU B 走{b['route_id']}，"
            f"输送段{a['segments'][1]}后扫码1秒，输送段{a['segments'][-1]}后称重2秒",
        )
        self.assertTrue(result["ready"], result["questions"])
        self.ok("confirm_design", revision=result["revision"])
        run = self.ok("run_simulation")
        report = self.ok("audit_run", run_id=run["run_id"])
        self.assertEqual(report["summary"]["overall_status"], "pass", report)

    def test_mcp_resume(self):
        import json
        import subprocess
        import sys

        def session(*calls):
            requests = [
                {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            ]
            for i, (name, args) in enumerate(calls, 2):
                requests.append(
                    {
                        "jsonrpc": "2.0",
                        "id": i,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": dict(project_id=self.pid, **args)},
                    }
                )
            proc = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "cad2sim.cli", "mcp", "--dir", str(self.root)],
                input="".join(json.dumps(r) + "\n" for r in requests),
                capture_output=True,
                timeout=60,
                check=True,
                text=True,
                encoding="utf8",
            )
            results = [json.loads(line)["result"] for line in proc.stdout.splitlines()]
            names = {tool["name"] for tool in results[1]["tools"]}
            self.assertTrue({"compile_process", "plan_routes", "disable_recipe", "audit_run"} <= names)
            for row in results[2:]:
                self.assertFalse(row["isError"], row)
            return [json.loads(r["content"][0]["text"]) for r in results[2:]]

        (draft,) = session(("compile_process", {"text": "扫码改为3秒，超限回流"}))
        self.assertFalse(draft["data"]["ready"])
        ctx, blocked, updated = session(
            ("get_context", {}),
            ("confirm_design", {"revision": draft["data"]["revision"]}),
            (
                "compile_process",
                {
                    "base_revision": draft["data"]["revision"],
                    "resolutions": {"超限回流": {"exclude_reason": "用户要求只验正常生产"}},
                },
            ),
        )
        self.assertEqual(ctx["data"]["design_draft"]["revision"], draft["data"]["revision"])
        self.assertNotEqual(blocked["status"], "ok")
        self.assertTrue(updated["data"]["ready"], updated)
        confirmed, run = session(
            ("confirm_design", {"revision": updated["data"]["revision"]}), ("run_simulation", {})
        )
        self.assertEqual(confirmed["status"], "ok")
        (audit,) = session(("audit_run", {"run_id": run["data"]["run_id"]}))
        self.assertEqual(audit["data"]["summary"]["overall_status"], "pass")

    def test_balance_mode_and_boundary(self):
        from cad2sim.quality.audit import audit_trace

        run = self.hub.simulate()["run_id"]
        trace = self.hub.ws.load_run_trace(run)
        trace["frames"].insert(1, {"t": 0.49999999, "remaining": 10, "in_transit": 0, "delivered": 0})
        trace["frames"].sort(key=lambda frame: frame["t"])
        self.assertEqual(audit_trace(trace)["summary"]["overall_status"], "pass")
        trace["frames"][5]["in_transit"] += 1
        report = audit_trace(trace)
        self.assertIn("Q08.replay_consistency", report["summary"]["blocking_failures"])
        trace["topology"]["mode"] = "agv"
        with self.assertRaisesRegex(ValueError, "模式"):
            audit_trace(trace)

    def test_wrong_units_and_conflicting_profile(self):
        op = {"op": "set", "target": "params.physical", "field": "item_pitch_m", "unit": "s", "value": 1}
        self.assertEqual(
            self.call("change_propose", changes=[op], request_id="u", base_revision=self.rev)["status"],
            "conflict",
        )
        self.hub.ws.save_profile("baseline", {"physical": {"item_pitch_m": 0.7}})
        self.assertNotEqual(self.call("compile_process", text="箱距600毫米")["status"], "ok")
        self.assertIsNone(self.ok("get_context")["design_draft"])

    def test_cli_mcp_and_profile_race(self):
        import json
        import subprocess
        import sys

        from cad2sim.pipeline import Cad2SimHub
        from cad2sim.runtime.tools import ToolCatalog

        command = [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            "-m",
            "cad2sim.cli",
            "tool",
            "call",
            "compile_process",
            "--dir",
            str(self.root / self.pid),
            "--args",
            json.dumps({"text": "称重改为4秒"}),
        ]
        run = subprocess.run(command, timeout=60, capture_output=True, check=True, text=True, encoding="utf8")
        draft = json.loads(run.stdout)["data"]
        self.assertTrue(draft["ready"])

        # Independent second client (ToolCatalog on reopened hub) reads draft & rejects stale confirm after profile update
        second_hub = Cad2SimHub(self.root / self.pid)
        second_cat = ToolCatalog(second_hub.registry)
        ctx = second_cat.call_tool("get_context", {}, {"hub": second_hub})["data"]
        self.assertEqual(ctx["design_draft"]["revision"], draft["revision"])
        self.hub.ws.save_profile("baseline", {"physical": {"item_pitch_m": 0.8}})
        response = second_cat.call_tool("confirm_design", {"revision": draft["revision"]}, {"hub": second_hub})
        self.assertNotEqual(response["status"], "ok")
        self.assertEqual(self.ok("get_context")["confirmed_revision"], self.rev)

    def test_tee_from_upload_to_replay(self):
        import base64

        import ezdxf

        self.pid = "tee"
        self.pm.create_project("tee", project_id=self.pid)
        doc = ezdxf.new("R2010")
        doc.header["$INSUNITS"] = 4
        for a, b in [((0, 0), (4000, 0)), ((2000, -1000), (2000, 0))]:
            doc.modelspace().add_line(a, b, dxfattribs={"layer": "CONVEYOR"})
        path = self.root / "tee.dxf"
        doc.saveas(path)
        self.ok("import_source", filename=path.name, content_b64=base64.b64encode(path.read_bytes()).decode())
        self.ok("parse_sources")
        step = self.ok(
            "compile_process", text="运行1小时，订单O1 SKU A 3箱，订单O2 SKU B 4箱，线速1米/秒，箱距0.4米"
        )
        self.assertFalse(step["ready"])
        joint = step["routes"]["junctions"][0]["id"]
        joined = self.ok("compile_process", decisions={joint: "join"})
        self.assertFalse(joined["ready"])
        ids = [p["route_id"] for p in joined["routes"]["candidates"]]
        wrong = self.ok(
            "plan_routes",
            decisions={joint: "join"},
            bindings=[{"route_id": i, "skus": [k]} for i, k in zip(ids, "AC")],
        )
        self.assertEqual(wrong["issues"][0]["code"], "missing_sku_routes")
        result = self.ok(
            "compile_process", bindings=[{"route_id": i, "skus": [k]} for i, k in zip(ids, "AB")]
        )
        self.assertTrue(result["ready"], result["questions"])
        self.ok("confirm_design", revision=result["revision"])
        rid = self.ok("run_simulation")["run_id"]
        self.assertEqual(self.ok("audit_run", run_id=rid)["summary"]["overall_status"], "pass")
        self.assertEqual(path.read_bytes(), (self.root / self.pid / "sources" / path.name).read_bytes())
