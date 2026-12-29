"""One entry point for CAD2Sim CLI, MCP and unified AI Tools."""

from __future__ import annotations

from pathlib import Path

from cad2sim.core import model
from cad2sim.core.design import Design
from cad2sim.core.diff import diff_layouts
from cad2sim.core.ir import deep_merge
from cad2sim.core.workspace import ProjectWorkspace
from cad2sim.kernel.engine import run_simulation
from cad2sim.quality.geometry import check_binding, check_layout, check_native, check_run
from cad2sim.runtime.registry import create_default_registry


class Cad2SimHub:
    def __init__(self, project_dir, registry=None, *, allow_external=False):
        self.ws = ProjectWorkspace(project_dir)
        self.registry = registry or create_default_registry()
        self.allow_external = allow_external
        if allow_external:
            self.registry.load_external_manifest(self.ws.root / "plugins.yml", allow_external=True)

    def propose(self, patch=None, use_ai=False):
        with self.ws.write_lock():
            return model.stage(self, patch or {}, use_ai)

    def confirm(self, revision):
        draft = self.ws.read_ir("draft")
        if (
            not draft
            or not revision
            or draft["revision"] != revision
            or draft["source"] != model.source_key(self.ws)
        ):
            raise ValueError("草稿已变更，请重新核对")
        if not draft["ready"] or draft["questions"] or draft["ai_questions"]:
            raise ValueError("请先处理待确认问题")
        confirmed = model.saved_design(self.ws)
        token = model.digest(
            [
                draft["source"],
                draft["design"],
                draft["summary"],
                draft["ai_questions"],
                draft["questions"],
                confirmed.get("revision"),
            ]
        )
        if token != revision:
            raise ValueError("确认版本已过期")
        parent_rev = confirmed.get("revision")
        new_conf = dict(
            source=draft["source"],
            design=draft["design"],
            revision=revision,
            parent_revision=parent_rev,
            drawing=draft["summary"]["cad"].get("sha256"),
            content_key=model.digest([draft["source"], draft["design"], revision]),
        )
        with self.ws.revision_write():
            if (model.saved_design(self.ws) != confirmed or self.ws.read_ir("draft") != draft
                    or model.source_key(self.ws) != draft["source"]):
                raise ValueError("确认版本已过期")
            if "profile_key" in draft["summary"] and draft["summary"]["profile_key"] != model.profile_key(self.ws):
                raise ValueError("工况已更新，请重新编译并核对参数")
            from cad2sim.core.changes import ensure_resolved
            ensure_resolved(self.ws)
            self.ws.write_json(self.ws.root / "design.json", new_conf)
            self.ws.save_revision_snapshot(
                revision,
                dict(new_conf, summary="Confirmed design draft",
                     strategy=self.ws.load_manifest().get("strategy", "fifo-default"),
                     strategy_params=self.ws.load_manifest().get("strategy_params", {})),
            )
            return self.ingest_all()

    def signature(self):
        return model.digest(["shipping-1", model.source_key(self.ws), model.saved_design(self.ws)])

    def current(self):
        build = self.ws.read_ir("build")
        return bool(build and build.get("key") == self.signature())

    def ingest_all(self):
        ws = self.ws
        signature = self.signature()
        conf = model.saved_design(ws)
        if conf and not model.reviewed(ws):
            raise ValueError("资料已变动，请重新建模确认")
        design = Design(**model.current_design(ws)).checked()
        data = model.collect(self, design)
        if signature != self.signature():
            raise ValueError("资料在解析时发生变动，请重试")
        approved = model.reviewed(ws)
        if data["cad"] and (not data["cad"]["unit_mm"] or not data["cad"]["entities"]):
            approved = False
        report = check_layout(data["layout"], data["cad"]) if approved and data["layout"] else None
        derived = ws.load_manifest().get("derived_plot")
        if report and derived and not data["cad"]:
            binding = check_binding(data["layout"], derived["binding"])
            report = dict(binding, basis="derived", plot_digest=derived["digest"])
        ws.invalidate()
        ready = []
        for kind in ("layout", "process", "params", "cad"):
            if data[kind]:
                ws.write_ir(kind, data[kind])
                if kind != "cad":
                    ready.append(kind)
        inferred = {
            item["key"]: item["role"]
            for item in data["cad"].get("candidates", [])
            if item["status"] == "inferred" and item["key"].startswith(("block:", "layer:"))
        }
        from cad2sim.plugins.inputs.recognition import template_for

        template = template_for(
            data["cad"], {**data["cad"].get("template_matches", {}), **inferred, **design["mapping"]}
        )
        ws.write_ir(
            "build", dict(key=signature, approved=approved, warnings=data["warnings"], template=template,
                          geometry_check=report)
        )
        return dict(ingested=data["ingested"], ir_ready=ready, approved=approved, warnings=data["warnings"],
                    geometry_check=report)

    def geometry_check(self, layout):
        if not self.current():
            raise ValueError("模型已过期，请重新解析图纸")
        return check_binding(layout, self.ws.read_ir("build").get("geometry_check"))

    def underlay(self, layout, report):
        from cad2sim.gui.exchange import drawing_paths
        from cad2sim.plugins.inputs.cad_dxf import source_hash

        check_binding(layout, report)
        if report["basis"] == "derived":
            plot = self.ws.read_json(self.ws.sources_dir / "linework.json", None)
            if not plot or model.digest(plot) != report["plot_digest"]:
                raise ValueError("工程封存线稿缺失或已变化")
            return plot
        drawing = report["drawing"]
        if not drawing:
            return None
        bounds = layout["bounds"]
        spec = {"drawing": drawing, "bounds_mm": [bounds[k] for k in ("x_min","y_min","x_max","y_max")]}
        factor = report["unit_mm"]
        if not any(path.suffix.lower() in (".dxf", ".dwg") and source_hash(path) == drawing
                   for entry, path in model.sources(self.ws)):
            raise ValueError("缺少快照对应的 CAD 原件，请核对图纸版本")
        key = model.digest(["ink-1", spec, factor])
        path = self.ws.record_path(self.ws.cache_dir, key)
        cached = self.ws.read_json(path, None)
        if cached and cached.get("digest") == model.digest([key, cached.get("plot")]):
            return cached["plot"]
        plot, _ = drawing_paths(self.ws, spec, factor, exchange=False)
        self.ws.write_json(path, dict(plot=plot, digest=model.digest([key, plot])))
        return plot

    def ledger(self):
        from cad2sim.core import changes
        result = dict(requirements=changes.list_requirements(self.ws), questions=changes.list_questions(self.ws))
        for clause in model.current_design(self.ws).get("intent", []):
            if clause.get("kind") == "process_template":
                result["audit_bindings"] = clause["audit_bindings"]
        return result

    def verify(self, profile_name=None, overrides=None):
        if not self.current():
            return dict(ok=False, error="尚未解析或输入已变化，请重新分析并确认", gates=[])
        bundle = dict(
            layout=self.ws.read_ir("layout"),
            process=self.ws.read_ir("process"),
            params=deep_merge(self.ws.resolve_params(profile_name), overrides or {}),
            out_dir=str(self.ws.out_dir),
            cache_dir=str(self.ws.cache_dir),
        )
        if self.ws.read_ir("build")["approved"]:
            try:
                report = self.geometry_check(bundle["layout"])
                bundle["geometry_check"] = report
            except ValueError as exc:
                return dict(ok=False, error=str(exc), gates=[])
        else:
            report = None
        from cad2sim.core import changes
        try:
            changes.ensure_resolved(self.ws)
        except ValueError as exc:
            return dict(ok=False, error=str(exc), gates=[])
        missing = [pid for pid in ("physics-validator", "conservation-guard", "verification-gate")
                   if self.registry.plugin_status(pid)["status"] != "ready"]
        if missing:
            return dict(ok=False, error="必要审查不可用 " + ", ".join(missing), gates=[])
        gates = []
        for mw in self.registry.by_kind("middleware"):
            result = self.registry.safe_call(mw.manifest.id, "before_simulate", bundle)
            gates.append(dict(plugin=mw.manifest.id, **result))
            if not result["ok"]:
                break
        errors = [i["message"] for g in gates for i in g.get("issues", []) if i["severity"] == "error"]
        if not self.ws.read_ir("build")["approved"]:
            errors.insert(0, "请先生成草稿并确认模型")
        return dict(ok=not errors and all(g["ok"] for g in gates), error=" · ".join(errors), gates=gates,
                    geometry_check=report)

    def exchange_study(self, scenario):
        """Separate pallet-level evidence from native box/3D runs."""
        from cad2sim.kernel.exchange import simulate_exchange
        from cad2sim.quality.exchange import audit_exchange

        ws = self.ws
        source = model.source_key(ws)
        trace = simulate_exchange(scenario)
        audit = audit_exchange(scenario, trace)
        if audit["status"] != "pass":
            raise ValueError(f"换盘仿真审查失败 {audit['examples']}")
        record = {"version": 1, "project": ws.root.name, "source": source, "scenario": scenario, "trace": trace}
        rid = "exchange-" + model.digest(record)[:24]
        with ws.write_lock():
            if source != model.source_key(ws):
                raise ValueError("计算中资料已变更，请重新确认")
            path = ws.record_path(ws.runs_dir, rid, ".exchange.json")
            if path.exists():
                if ws.read_json(path) != record:
                    raise ValueError("历史换盘记录不一致")
            else:
                ws.write_json(path, record)
        return {"run_id": rid, "source": source, "kpi": trace["kpi"], "audit": audit}

    def review_exchange(self, rid, details=False):
        from cad2sim.quality.exchange import audit_exchange

        ws = self.ws
        record = ws.read_json(ws.record_path(ws.runs_dir, rid, ".exchange.json"))
        if not record or record.get("project") != ws.root.name or rid != "exchange-" + model.digest(record)[:24]:
            raise ValueError("本工程无该换盘运行或记录已变化")
        trace = record["trace"]
        return {"run_id": rid, "source": record["source"], "scenario": record["scenario"],
                "kpi": trace["kpi"], "source_current": record["source"] == model.source_key(ws),
                "audit": audit_exchange(record["scenario"], trace), **({"trace":trace} if details else {})}

    def export_exchange(self, rid, layout, *, conflict_policy: str = "reject"):
        import tempfile
        from pathlib import Path

        from cad2sim.gui.exchange import geometry, render, replay

        ws = self.ws
        record = self.review_exchange(rid, details=True)
        if not record["source_current"] or record["audit"]["status"] != "pass":
            raise ValueError("需要当前资料下审查通过的换盘运行")
        geo = geometry(self, layout, record["scenario"])
        html = render(geo, {"baseline": replay(record, "原始工况")}, "baseline")
        layout_digest = model.digest(layout)[:12]
        ws.ensure_dirs()

        def _verify_source() -> None:
            if record["source"] != model.source_key(ws):
                raise ValueError("导出期间资料变化")

        with tempfile.TemporaryDirectory(dir=ws.out_dir, prefix=".stage-exchange-") as stage_dir:
            staged = Path(stage_dir) / f"{rid}-{layout_digest}.html"
            staged.write_text(html, encoding="utf8")
            published = ws.publish_html(
                staged,
                "exchange",
                run_id=rid,
                layout_digest=layout_digest,
                source_key=record["source"],
                audit_status=record["audit"]["status"],
                conflict_policy=conflict_policy,
                verify_under_lock=_verify_source,
            )
            diagnostic = (model.inspection_cad(ws) or {}).get("diagnostic")
        return {
            "path": published["path"],
            "page_id": published["page_id"],
            "delivery_sha256": published["sha256"],
            **({"backup_path": published["backup_path"]} if "backup_path" in published else {}),
            "entities": geo["entities"],
            "expanded": geo["expanded"],
            "geometry_check": geo["geometry_check"],
            "skipped": geo["skipped"],
            "diagnostic": diagnostic,
        }

    def evaluate_bundle(
        self,
        *,
        layout: dict,
        process: dict,
        params: dict,
        geometry_check: dict | None,
        ledger: dict,
        strategy_id: str,
        profile_name: str = "baseline",
        service_noise: float = 0.0,
        strategy_obj=None,
        strategy_params: dict | None = None,
        run_id: str | None = None,
        model_revision: str = "reviewed",
        overrides: dict | None = None,
        build_key: str | None = None,
        warnings: list | None = None,
        write_verification_html: bool = False,
        cache_dir: Path | None = None,
    ):
        """Pure, side-effect-free simulation + middleware + requirement audit path shared by normal runs and experiments."""
        if self.registry.plugin_status("engine-native")["status"] != "ready":
            raise ValueError("原生引擎不可用")
        missing = [
            pid
            for pid in ("physics-validator", "conservation-guard", "verification-gate")
            if self.registry.plugin_status(pid)["status"] != "ready"
        ]
        if missing:
            raise ValueError("必要审查不可用 " + ", ".join(missing))

        from cad2sim.plugins.strategies.policies import resolve_strategy_instance, require_strategy_support

        if strategy_obj is None and strategy_params is None:
            manifest = self.ws.load_manifest()
            if strategy_id == manifest.get("strategy"):
                strategy_params = manifest.get("strategy_params")
        strategy = strategy_obj or resolve_strategy_instance(self, strategy_id, strategy_params, process=process)
        require_strategy_support(strategy, layout, process, params)
        pre_bundle = dict(
            layout=layout,
            process=process,
            params=params,
            geometry_check=geometry_check,
        )
        if write_verification_html:
            pre_bundle["out_dir"] = str(self.ws.out_dir)
            pre_bundle["cache_dir"] = str(cache_dir or self.ws.cache_dir)
        for mw in self.registry.by_kind("middleware"):
            res = self.registry.safe_call(mw.manifest.id, "before_simulate", pre_bundle)
            if not res["ok"]:
                errs = [i["message"] for i in res.get("issues", []) if i.get("severity") == "error"]
                raise ValueError(" · ".join(errs) or f"{mw.manifest.id} 校验失败")

        bundle = dict(layout=layout, process=process, params=params)
        trace = run_simulation(
            **bundle,
            strategy=strategy,
            profile_name=profile_name,
            service_noise=service_noise,
        )
        if geometry_check:
            trace["geometry_check"].update(geometry_check)

        audits = []
        for mw in self.registry.by_kind("middleware"):
            result = self.registry.safe_call(mw.manifest.id, "after_simulate", bundle, trace)
            if not result["ok"]:
                raise ValueError(f"{mw.manifest.id} 审计失败 {result.get('issues')}")
            audits.append(dict(plugin=mw.manifest.id, **result))

        if ledger.get("requirements"):
            from cad2sim.quality.checks import audit_requirements
            from cad2sim.quality.events import extract_events_from_native_trace

            trace["business_checks"] = audit_requirements(
                ledger["requirements"],
                extract_events_from_native_trace(trace)["events"],
            )

        params_key = model.digest(params)
        eff_run_id = run_id or ("run-" + model.digest([build_key or "", params_key, strategy_id, strategy_params, profile_name, ledger])[:12])
        trace.update(
            run_id=eff_run_id,
            model_revision=model_revision,
            audits=audits,
            ledger_key=model.digest(ledger),
            overrides=overrides or {},
            params_key=params_key,
            build_key=build_key,
        )
        snapshot = dict(
            bundle,
            ledger=ledger,
            warnings=list(warnings or []),
            geometry_check=geometry_check,
        )
        trace["snapshot_key"] = model.digest(snapshot)
        return trace, snapshot

    def simulate(self, profile_name=None, strategy_id=None, overrides=None):
        from datetime import datetime, timezone

        manifest = self.ws.load_manifest()
        prof = profile_name or manifest.get("active_profile", "baseline")
        strat = strategy_id or manifest.get("strategy", "fifo-default")
        if self.registry.plugin_status("engine-native")["status"] != "ready":
            raise ValueError("原生引擎不可用")
        from cad2sim.core import changes

        key = self.signature()
        build = self.ws.read_ir("build")
        if not build or build.get("key") != key:
            raise ValueError("尚未解析或输入已变化，请重新分析并确认")
        if not build.get("approved"):
            raise ValueError("请先生成草稿并确认模型")
        ledger = self.ledger()
        changes.ensure_resolved(self.ws)
        params = deep_merge(self.ws.resolve_params(prof), overrides or {})
        layout = self.ws.read_ir("layout")
        process = self.ws.read_ir("process")
        geometry = self.geometry_check(layout)
        model_rev = model.saved_design(self.ws).get("revision") or "reviewed"
        params_key = model.digest(params)
        run_id = "run-" + model.digest([key, params_key, strat, prof, ledger])[:12]
        trace, snapshot = self.evaluate_bundle(
            layout=layout,
            process=process,
            params=params,
            geometry_check=geometry,
            ledger=ledger,
            strategy_id=strat,
            profile_name=prof,
            run_id=run_id,
            model_revision=model_rev,
            overrides=overrides or {},
            build_key=key,
            warnings=build.get("warnings", []),
            write_verification_html=False,
        )
        if self.signature() != key or self.ledger() != ledger:
            raise ValueError("计算中资料已变化，请重新确认")
        with self.ws.write_lock():
            if self.signature() != key or self.ledger() != ledger:
                raise ValueError("保存前工程已变化，请重新确认")
            self.ws._record_run(
                {
                    "run_id": run_id,
                    "project_id": self.ws.root.name,
                    "model_revision": model_rev,
                    "engine": "cad2sim-native",
                    "engine_version": "2.2.0",
                    "strategy": strat,
                    "profile": prof,
                    "overrides": overrides or {},
                    "seed": int(params.get("seed", 1)),
                    "duration_s": float(trace.get("duration_s", trace.get("kpis", {}).get("makespan_sec", 0.0))),
                    "input_digest": params_key[:16],
                    "status": "ok",
                    "kpis": trace.get("kpis", {}),
                    "created_at": datetime.now(timezone.utc).isoformat(),
                },
                trace=dict(trace, snapshot=snapshot),
            )
            if not overrides:
                self.ws.write_ir("trace", trace)
                self.ws.write_ir("result", dict(run_id=run_id, kpis=trace["kpis"], profile=prof, strategy=strat))
        return trace

    def last_run(self):
        if not self.current():
            return None
        trace = self.ws.read_ir("trace")
        if trace and trace.get("ledger_key") and trace["ledger_key"] != model.digest(self.ledger()):
            return None
        if trace and trace.get("build_key") == self.ws.read_ir("build")["key"]:
            params = deep_merge(self.ws.resolve_params(trace["profile"]), trace["overrides"])
            if trace["params_key"] == model.digest(params):
                layout = self.ws.read_ir("layout")
                geometry = self.geometry_check(layout)
                checked = check_native(layout, self.ws.read_ir("process"), params, trace)
                if trace.get("geometry_check") != {**geometry, **checked}:
                    raise ValueError("回放几何核验记录已变化，请重算")
                return trace
        return None

    def compute_cad_diff(self, old_dxf, new_dxf, item_pitch_m=0.4):
        draft = self.ws.read_ir("draft") or {}
        design = draft["design"] if draft.get("source") == model.source_key(self.ws) else model.current_design(self.ws)
        a, b = [
            self.registry.safe_call("cad-dxf", "ingest", Path(path), {"design": design})["layout"] for path in (old_dxf, new_dxf)
        ]
        return diff_layouts(a, b, item_pitch_m=item_pitch_m)

    def _delivery_inputs(self, output_plugin_id, trace):
        audits = {a["plugin"] for a in trace.get("audits", []) if a.get("ok")}
        if not {"physics-validator", "conservation-guard", "verification-gate"} <= audits:
            raise ValueError("运行缺少必要审查记录，请重算")
        snapshot = trace.get("snapshot")
        from cad2sim.core.design import process_mode
        if snapshot and (process_mode(snapshot["process"]) == "conveyor" or snapshot["process"].get("rules", {}).get("loading_fleet")):
            from cad2sim.quality.audit import audit_trace
            audit = audit_trace(trace)
            if audit["summary"]["overall_status"] != "pass":
                raise ValueError(f"独立审查未通过，请用 audit_run 核查 {audit['summary']['blocking_failures']}")
            geometry = audit["geometry_check"]
        else:
            geometry = check_run(trace)
        if output_plugin_id == "project":
            raise ValueError("已移除带 start.cmd 的可编辑 ZIP 打包，请使用 html-bundle 输出单文件全结果离线 HTML")
        manifest = self.ws.load_manifest()
        bundle = dict(
            **snapshot,
            project=dict(id=self.ws.root.name, name=manifest.get("name", self.ws.root.name)),
            sources=manifest.get("sources", []),
            plugins=self.registry.list_manifests(),
            profiles=self.ws.list_profiles(),
        )
        trace = {k: v for k, v in trace.items() if k != "snapshot"}
        if snapshot["process"].get("rules", {}).get("loading_fleet"):
            trace["delivery_checks"] = audit["checks"]
        if output_plugin_id in ("web-25d", "html-bundle"):
            plot = self.underlay(snapshot["layout"], geometry)
            if geometry["basis"] != "model_only" and (not plot or not any(plot["ink"])):
                raise ValueError("范围内无可绘制的 CAD 线条，无法交付原图叠加")
            bundle["underlay"] = plot
        return bundle, trace

    def deliver(
        self,
        output_plugin_id,
        profile_name=None,
        strategy_id=None,
        *,
        run_id=None,
        allow_simulate=False,
        conflict_policy: str = "reject",
    ):
        import tempfile

        expected_sig = self.signature() if not run_id else None
        if run_id:
            trace = self.ws.load_run_trace(run_id)
            if not trace:
                raise ValueError(f"未找到指定运行记录 {run_id}")
        else:
            trace = self.last_run()
            if (
                not trace
                or (profile_name and trace["profile"] != profile_name)
                or (strategy_id and trace["strategy"] != strategy_id)
            ):
                if not allow_simulate:
                    raise ValueError("当前没有匹配的已计算运行结果，请先运行仿真或指定已有 run_id")
                trace = self.simulate(profile_name, strategy_id)
                expected_sig = self.signature()
        if trace.get("engine") == "engine-openflow3d":
            raise ValueError("此运行需要 OpenFlow3D 专用导出")
        if (profile_name and trace["profile"] != profile_name) or (strategy_id and trace["strategy"] != strategy_id):
            raise ValueError("指定运行与工况或策略不符")
        if not run_id and trace.get("snapshot_key"):
            trace = self.ws.load_run_trace(trace["run_id"]) or {}
        saved = trace
        bundle, trace = self._delivery_inputs(output_plugin_id, trace)

        def _verify_under_lock() -> None:
            if expected_sig is not None and self.signature() != expected_sig:
                raise ValueError("交付期间工程资料或确认版本已变化，请重新验证后发布")
            if self.ws.load_run_trace(trace["run_id"]) != saved:
                raise ValueError("交付期间运行记录已变化")

        if self.registry.get(output_plugin_id).manifest.kind != "output":
            raise ValueError("需要选择输出插件")

        if output_plugin_id in ("html-bundle", "report-html"):
            self.ws.ensure_dirs()
            path_key = "html_path" if output_plugin_id == "html-bundle" else "report_path"

            with tempfile.TemporaryDirectory(dir=self.ws.out_dir, prefix=f".stage-{output_plugin_id}-") as stage_dir:
                result = self.registry.safe_call(output_plugin_id, "deliver", bundle, trace, Path(stage_dir))
                if not isinstance(result, dict) or not result.get("ok"):
                    raise ValueError(f"输出插件 {output_plugin_id} 渲染失败")
                staged_file = Path(result[path_key])
                published = self.ws.publish_html(
                    staged_file,
                    output_plugin_id,
                    run_id=trace["run_id"],
                    model_revision=trace.get("model_revision"),
                    source_key=model.source_key(self.ws),
                    audit_status="pass",
                    conflict_policy=conflict_policy,
                    verify_under_lock=_verify_under_lock,
                )
            out = dict(result, run_id=trace["run_id"], geometry_check=trace["geometry_check"], delivery_sha256=published["sha256"])
            out[path_key] = published["path"]
            out["page_id"] = published["page_id"]
            out["size_kb"] = round(published["size_bytes"] / 1024, 1)
            if "backup_path" in published:
                out["backup_path"] = published["backup_path"]
            return out

        if output_plugin_id == "web-25d":
            self.ws.ensure_dirs()
            with tempfile.TemporaryDirectory(dir=self.ws.out_dir, prefix=".stage-web-") as stage:
                result = self.registry.safe_call(output_plugin_id, "deliver", bundle, trace, Path(stage))
                data = Path(result["payload_path"]).read_bytes()
                with self.ws.write_lock():
                    _verify_under_lock()
                    result.update(self.ws.publish_payload(data, conflict_policy))
        else:
            result = self.registry.safe_call(output_plugin_id, "deliver", bundle, trace, self.ws.out_dir)
        return dict(result, run_id=trace["run_id"], geometry_check=trace["geometry_check"])
