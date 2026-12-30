"""PLAN-5 Batch 5 (P9 + P10) verification tests:
- P9: Shared offline comparison and candidate pages, main HTML preservation,
      byte-budget omission disclosure, pre-publish trace_digest tamper refusal, and offline Playwright verification
      on a Chinese + space path (zero JS/network errors, CAD alignment <= 0.1px, seek determinism, candidate switch).
- P10: Strict separation of view/export vs adoption, propose_adoption -> confirm_change -> formal run_simulation ->
       audit & KPI parity -> root deliver_run -> restore_revision rollback, stale experiment blocking, hand-edited
       HTML conflict, reproduction manifest (exact_same_version & historical_read_only), and protected archival.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cad2sim.core import changes as changes_mod
from cad2sim.core import experiments as exp
from cad2sim.core import model
from cad2sim.core.offline import unpack
from cad2sim.pipeline import Cad2SimHub
from cad2sim.plugins.outputs.compare_html import (
    deliver_experiment_compare,
    deliver_single_candidate,
)
from cad2sim.plugins.strategies.policies import create_strategy_extension
from cad2sim.runtime.tools import ToolCatalog
from tests.fixtures.baseline_scenarios import build_synthetic_dual_line_shipping_project

ROOT = Path(__file__).resolve().parents[1]


def _find_playwright_python() -> str | None:
    """Locate a Python interpreter with Playwright installed (current venv or Windows system Python)."""
    candidates = [
        sys.executable,
        r"C:\Users\ASUS\AppData\Local\Programs\Python\Python313\python.exe",
    ]
    for exe in candidates:
        if not exe or not Path(exe).is_file():
            continue
        proc = subprocess.run(
            [exe, "-c", "import playwright.sync_api"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0:
            return exe
    return None


class TestPlan5P9P10CompareAndAdoption(unittest.TestCase):
    def test_p9_compare_html_chinese_space_path_tamper_refusal_and_offline_browser(self) -> None:
        with TemporaryDirectory() as tmp:
            # Chinese + spaces directory name (P9 requirement)
            root = Path(tmp) / "中文 空格 对比工程"
            hub = Cad2SimHub(build_synthetic_dual_line_shipping_project(root))
            cat = ToolCatalog(hub.registry)
            ctx = {"hub": hub, "project_id": root.name}

            # Publish main formal offline HTML first and record exact bytes
            formal = hub.simulate("baseline", "palletizing-priority")
            hub.deliver("html-bundle", run_id=formal["run_id"])
            main_html = root / "cad2sim_offline.html"
            self.assertTrue(main_html.is_file())
            main_html_before = main_html.read_bytes()

            # Create experiment with baseline + 2 valid strategies + 1 invalid rejected proposal
            created = exp.create_experiment(
                hub,
                name="P9 离线对比与浏览器验证",
                baseline_strategy="palletizing-priority",
                budget={"max_candidates": 8, "max_solves": 20},
            )
            eid = created["experiment_id"]
            prop = exp.propose_candidates(
                hub,
                eid,
                [
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"lane_release_policy": "first_pallet_ready"},
                        "hypothesis": "首托就绪延迟占线",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"sku_policy": "reuse_dispatch_first"},
                        "hypothesis": "优先复用中转位余料",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "resource_overrides": {"params.agv.count": 9},
                        "hypothesis": "非法在 A 层改资源的反例候选",
                    },
                ],
            )
            self.assertEqual(len(prop["accepted"]), 2)
            self.assertEqual(len(prop["rejected"]), 1)
            cand1_id = prop["accepted"][0]["candidate_id"]
            exp.run_experiment_queue(hub, eid, max_workers=1)

            # 1. Publish compare HTML to project root & verify main replay bytes preserved
            pub_cmp = cat.call_tool("deliver_experiment", {"experiment_id": eid, "max_embed_mb": 40.0}, ctx)
            self.assertEqual(pub_cmp["status"], "ok", pub_cmp.get("summary"))
            cmp_path = Path(pub_cmp["data"]["html_path"])
            self.assertEqual(cmp_path, root / "cad2sim_offline.html")
            self.assertTrue(cmp_path.is_file())
            self.assertEqual(unpack(main_html.read_bytes(), hub.ws.load_deliveries()[main_html.name])["html-bundle"][1], main_html_before)
            self.assertGreaterEqual(len(pub_cmp["data"]["embedded_candidates"]), 2)

            # 2. Export single candidate HTML to root & verify main replay bytes preserved
            pub_one = cat.call_tool("deliver_candidate", {"experiment_id": eid, "candidate_id": cand1_id}, ctx)
            self.assertEqual(pub_one["status"], "ok", pub_one.get("summary"))
            one_path = Path(pub_one["data"]["html_path"])
            self.assertEqual(one_path.parent, root)
            self.assertTrue(one_path.name.startswith("cad2sim_") and one_path.name.endswith(".html"))
            self.assertEqual(one_path, cmp_path)
            self.assertEqual(list(root.glob("*.html")), [cmp_path])
            self.assertEqual(unpack(main_html.read_bytes(), hub.ws.load_deliveries()[main_html.name])["html-bundle"][1], main_html_before)

            # 3. Tight byte budget test: verify omitted_replay_candidates disclosed cleanly
            pub_tight = deliver_experiment_compare(hub, eid, max_embed_mb=0.01, conflict_policy="overwrite")
            self.assertGreaterEqual(len(pub_tight["omitted_replay_candidates"]), 1)
            # Re-publish full compare HTML for browser check
            deliver_experiment_compare(hub, eid, max_embed_mb=40.0, conflict_policy="overwrite")

            # 4. Pre-publish tamper refusal: alter persisted trace.json -> MUST refuse publishing!
            st = exp.load_experiment_state(hub.ws, eid)
            base_att = next(a for a in st["attempts"].values() if a["candidate_id"] == "cand-baseline")
            tr_path = exp.experiment_dir(hub.ws, eid) / "candidates" / "attempts" / f"{base_att['attempt_id']}.trace.json"
            orig_bytes = tr_path.read_bytes()
            try:
                tampered = json.loads(orig_bytes.decode("utf-8"))
                tampered["duration_s"] = 123456.78
                tr_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
                with self.assertRaises(ValueError) as ctx_err:
                    deliver_experiment_compare(hub, eid, conflict_policy="overwrite")
                self.assertIn("摘要不匹配", str(ctx_err.exception))
            finally:
                tr_path.write_bytes(orig_bytes)

            # 5. Offline Playwright browser verification on Chinese + space path
            pw_py = _find_playwright_python()
            if pw_py:
                def check_page(path):
                    return subprocess.run(
                        [pw_py, "-B", "-X", "utf8", str(ROOT / "cad2sim" / "quality" / "check_compare_view.py"), str(path)],
                        capture_output=True, text=True, encoding="utf-8", timeout=90,
                    )

                proc = check_page(cmp_path)
                self.assertEqual(proc.returncode, 0, f"Playwright check failed: {proc.stderr}\n{proc.stdout}")
                report = json.loads(proc.stdout)
                self.assertTrue(report["ok"])
                self.assertTrue(report["seek_deterministic"])
                self.assertEqual(report["network_requests"], 0)
                self.assertEqual(report["js_errors"], 0)
                self.assertIsNotNone(report["switched_candidate"])
                self.assertEqual(report["excluded_displayed"], 1)

                pages = unpack(cmp_path.read_bytes(), hub.ws.load_deliveries()[cmp_path.name])
                comparison = pages[f"experiment-compare:{eid}"][1]
                wrong_batch = Path(tmp) / "wrong-batch.html"
                wrong_batch.write_bytes(comparison.replace(b'B${esc(cb.batch)}', b'B999'))
                rejected = check_page(wrong_batch)
                self.assertNotEqual(rejected.returncode, 0)
                self.assertIn("批次下钻表编号或顺序不符", rejected.stderr)

    def test_p10_adoption_formal_verify_rollback_repro_and_negative_guards(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "p10_adopt_lifecycle"
            hub = Cad2SimHub(build_synthetic_dual_line_shipping_project(root))
            cat = ToolCatalog(hub.registry)
            ctx = {"hub": hub, "project_id": root.name}

            orig_rev = model.saved_design(hub.ws)["revision"]
            orig_design_bytes = (root / "design.json").read_bytes()
            orig_manifest_strat = hub.ws.load_manifest().get("strategy")
            formal0 = hub.simulate("baseline", orig_manifest_strat)
            hub.deliver("html-bundle", run_id=formal0["run_id"])
            main_html = root / "cad2sim_offline.html"
            main_html_0 = main_html.read_bytes()

            # Register a private strategy to exercise frozen reproduction and live adoption separately
            create_strategy_extension(
                hub,
                strategy_id="p10-local-strat",
                name="P10 本地策略",
                version="1.0.0",
                proposal={
                    "problem": "装车线占用偏高",
                    "hypothesis": "延迟占线可改善",
                    "tunable_hooks": ["lane_release"],
                    "expected_change": "改变放线时机",
                    "failure_risk": "需保证 WIP 空间",
                    "test_scenarios": ["synthetic"],
                },
                policies={"lane_release_policy": "first_pallet_ready", "sku_policy": "reuse_dispatch_first"},
                supported_engines=["dual_line_shipping"],
            )

            created = exp.create_experiment(
                hub,
                name="P10 采纳复现与回退闭环",
                baseline_strategy="palletizing-priority",
                budget={"max_candidates": 8, "max_solves": 20},
            )
            eid = created["experiment_id"]
            prop = exp.propose_candidates(
                hub,
                eid,
                [
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "strategy_params": {"lane_release_policy": "first_pallet_ready", "sku_policy": "reuse_dispatch_first"},
                        "hypothesis": "待采纳策略候选",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "p10-local-strat",
                        "hypothesis": "验证冻结策略的独立复算与证据缺失降级",
                    },
                    {
                        "layer": "A_strategy",
                        "strategy": "policy-composite",
                        "resource_overrides": {"params.agv.count": 99},
                        "hypothesis": "非法候选不可采纳",
                    },
                ],
            )
            adopt_cid = prop["accepted"][0]["candidate_id"]
            local_cid = prop["accepted"][1]["candidate_id"]
            invalid_cid = prop["rejected"][0]["candidate_id"]
            exp.run_experiment_queue(hub, eid, max_workers=1)

            # 1. Viewing/exporting compare & candidate HTML MUST NOT mutate design.json or main HTML
            cat.call_tool("deliver_experiment", {"experiment_id": eid}, ctx)
            cat.call_tool("deliver_candidate", {"experiment_id": eid, "candidate_id": adopt_cid}, ctx)
            self.assertEqual((root / "design.json").read_bytes(), orig_design_bytes)
            self.assertEqual(unpack(main_html.read_bytes(), hub.ws.load_deliveries()[main_html.name])["html-bundle"][1], main_html_0)

            # 2. Invalid candidate adoption MUST be rejected
            bad_adopt = cat.call_tool("propose_adoption", {"experiment_id": eid, "candidate_id": invalid_cid}, ctx)
            self.assertEqual(bad_adopt["status"], "failed")

            # 3. Reproduction manifest: read-only (execute=False) uses 0 solves; execute=True matches exact_digest!
            solves_before = exp.load_experiment_state(hub.ws, eid)["budget_used"]["solves"]
            repro_ro = cat.call_tool("reproduce_candidate", {"experiment_id": eid, "candidate_id": adopt_cid, "execute": False}, ctx)
            self.assertEqual(repro_ro["status"], "ok")
            self.assertEqual(repro_ro["data"]["reproducibility_level"], "exact_same_version")
            self.assertEqual(exp.load_experiment_state(hub.ws, eid)["budget_used"]["solves"], solves_before)

            repro_live = cat.call_tool("reproduce_candidate", {"experiment_id": eid, "candidate_id": adopt_cid, "execute": True}, ctx)
            self.assertEqual(repro_live["status"], "ok")
            self.assertTrue(repro_live["data"]["live_verification"]["exact_digest_match"])
            self.assertGreater(exp.load_experiment_state(hub.ws, eid)["budget_used"]["solves"], solves_before)

            # 4. Frozen declarative policies survive source deletion. Missing snapshots must still block execution.
            local_strat_file = hub.ws.experiments_dir / "_strategies" / "p10-local-strat.json"
            local_strat_file.unlink()
            frozen_args = {"experiment_id": eid, "candidate_id": local_cid, "execute": True}
            frozen_replay = cat.call_tool("reproduce_candidate", frozen_args, ctx)
            self.assertEqual(frozen_replay["status"], "ok", frozen_replay["summary"])
            self.assertTrue(frozen_replay["data"]["live_verification"]["exact_digest_match"])
            self.assertEqual(cat.call_tool("propose_adoption", {"experiment_id": eid, "candidate_id": local_cid},
                                           ctx)["status"], "failed")
            snap = exp.experiment_dir(hub.ws, eid) / "snapshots" / (created["snapshot_digest"] + ".json")
            snap_bytes = snap.read_bytes()
            snap.unlink()
            repro_hist = cat.call_tool("reproduce_candidate", {"experiment_id": eid, "candidate_id": local_cid, "execute": False}, ctx)
            self.assertEqual(repro_hist["status"], "ok")
            self.assertEqual(repro_hist["data"]["reproducibility_level"], "historical_read_only")
            self.assertTrue(repro_hist["data"]["missing_items"])
            repro_hist_exec = cat.call_tool("reproduce_candidate", {"experiment_id": eid, "candidate_id": local_cid, "execute": True}, ctx)
            self.assertEqual(repro_hist_exec["status"], "unsupported")
            snap.write_bytes(snap_bytes)

            # 5. Propose adoption -> generates standard changes draft WITHOUT mutating design.json!
            adopt_res = cat.call_tool("propose_adoption", {"experiment_id": eid, "candidate_id": adopt_cid}, ctx)
            self.assertEqual(adopt_res["status"], "ok", adopt_res.get("summary"))
            self.assertFalse(adopt_res["data"]["confirmed_mutated"])
            draft_id = adopt_res["data"]["draft_id"]
            self.assertTrue(draft_id.startswith("chg-"))
            self.assertEqual((root / "design.json").read_bytes(), orig_design_bytes)

            # 6. Confirm adoption via existing confirm_change -> formal run_simulation -> KPI parity -> root deliver_run!
            conf_res = cat.call_tool("confirm_change", {"draft_id": draft_id}, ctx)
            self.assertEqual(conf_res["status"], "ok", conf_res.get("summary"))
            new_rev = conf_res["data"]["revision"]
            self.assertNotEqual(new_rev, orig_rev)
            self.assertEqual(hub.ws.load_manifest().get("strategy"), "policy-composite")

            # Stale experiment adoption MUST now be blocked because confirmed revision advanced!
            stale_adopt = cat.call_tool("propose_adoption", {"experiment_id": eid, "candidate_id": adopt_cid}, ctx)
            self.assertEqual(stale_adopt["status"], "conflict")

            # Run formal simulation using newly adopted strategy & rules and verify KPI parity!
            formal1 = hub.simulate("baseline", hub.ws.load_manifest().get("strategy"))
            parity = exp.verify_adopted_run(hub, eid, adopt_cid, formal1["run_id"])
            self.assertTrue(parity["ok"], parity)
            verified = cat.call_tool("verify_adopted_run", {"experiment_id": eid, "candidate_id": adopt_cid,
                                                           "formal_run_id": formal1["run_id"]}, ctx)
            self.assertEqual(verified["data"]["validation"], parity)

            # Hand-edited cad2sim_offline.html conflict guard before publishing new formal HTML
            main_html.write_text(main_html.read_text(encoding="utf-8") + "\n<!-- user hand edit -->", encoding="utf-8")
            deliv_conflict = cat.call_tool("deliver_run", {"run_id": formal1["run_id"], "output_format": "html-bundle"}, ctx)
            self.assertEqual(deliv_conflict["status"], "conflict")
            deliv_bak = cat.call_tool(
                "deliver_run",
                {"run_id": formal1["run_id"], "output_format": "html-bundle", "conflict_policy": "backup_and_replace"},
                ctx,
            )
            self.assertEqual(deliv_bak["status"], "ok")
            self.assertTrue(Path(deliv_bak["data"]["delivery"]["backup_path"]).is_file())

            # 7. Explicit non-destructive rollback via restore_revision -> restores original strategy & design!
            rb_res = cat.call_tool("restore_revision", {"target_revision": orig_rev}, ctx)
            self.assertEqual(rb_res["status"], "ok", rb_res.get("summary"))
            self.assertEqual(hub.ws.load_manifest().get("strategy"), orig_manifest_strat)
            restored_rules = model.current_design(hub.ws).get("rules") or {}
            self.assertIsNone(restored_rules.get("lane_release_policy"))

            # 8. Protected archive preserves evidence & referenced root deliveries
            arch = cat.call_tool("archive_experiment", {"experiment_id": eid, "reason": "完成归档"}, ctx)
            self.assertEqual(arch["status"], "ok")
            self.assertEqual(arch["data"]["status"], "archived")
            self.assertTrue(arch["data"]["evidence_preserved"])
            self.assertIn("cad2sim_offline.html", arch["data"]["referenced_root_deliveries"])
            self.assertTrue((exp.experiment_dir(hub.ws, eid) / "reproduction.json").is_file())


if __name__ == "__main__":
    unittest.main()
