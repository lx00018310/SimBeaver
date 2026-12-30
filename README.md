<div align="center">

<img src="docs/assets/simbeaver-icon.png" width="136" height="136" alt="SimBeaver logo" />

<h1>SimBeaver</h1>

<h3>CAD-to-Simulation AI · Your CAD drawings. Real physics. Any AI agent.</h3>

<p>
  <strong>Hand real DWG/DXF factory layouts, process specs, and order tables to Claude Code, Codex, Gemini, or any MCP agent.</strong><br/>
  SimBeaver builds 1:1 millimeter-accurate discrete-event simulations, runs independent quality audits,<br/>
  and outputs a single self-contained offline HTML report you can open in any browser.
</p>

<p>
  <img src="docs/assets/badges.svg" alt="SimBeaver v0.1.0 · Python 3.10+ · Node 20+ · 89 MCP Tools · MIT · Windows / macOS / Linux · CLI + stdio MCP" />
</p>

<p>
  <a href="#quick-start">Quick Start</a> ·
  <a href="#how-it-works">How It Works</a> ·
  <a href="docs/TOOLS.md">89 Tools</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture</a> ·
  <a href="docs/PROGRESS.md">Progress</a> ·
  <a href="skills/cad2sim/SKILL.md">Agent Skill</a> ·
  <strong>English</strong> ·
  <a href="README.zh-CN.md">简体中文</a>
</p>

</div>

---

## What is SimBeaver?

**SimBeaver** (Python package & CLI: `cad2sim` / `simbeaver`) is an open-source, local-first, **AI-agent-native CAD-to-Simulation toolkit** for intralogistics, warehousing, palletizing, conveyor routing, and AGV/AMR fleet engineering.

Instead of manually redrawing factory layouts inside heavyweight desktop simulation GUIs, you connect SimBeaver to your AI coding agent via **CLI** or **stdio MCP**. The agent reads your actual AutoCAD **DWG/DXF** drawings, Excel order/SKU sheets, and Markdown/PPTX process specifications, verifies millimeter geometry and physics constraints with you, runs deterministic discrete-event simulations (Native DES or `openflow3d@1.0.0`), executes independent **Q01–Q09** audits, and produces a **single self-contained offline HTML report** (`cad2sim_offline.html`) with 2.5D/plan-view CAD overlay replay, KPIs, utilization charts, order traces, and audit evidence.

## Why SimBeaver?

- **1:1 Millimeter CAD Grounding** — Stations, conveyors, and AGV/AMR paths are derived directly from source DWG/DXF coordinates with original linework overlay and top-down plan verification (`<= 0.1 px` projection check). No hand-drawn approximations or artificial rescaling.
- **Built for AI Agents (CLI + stdio MCP)** — 89 schema-validated tools organized into 11 functional domains, with structured discovery (`find_tools`, `describe_tool`), constrained parameter edits (`change_propose` → `confirm_change`), layered diagnosis & optimization (`diagnose_run`, `create_experiment`, `optimize_experiment`, `compare_experiment`), and revision rollback. No always-on web server or built-in reverse LLM calls.
- **Independent Verification & Zero-Hallucination Gates** — Simulation completion never equals engineering sign-off. Independent checks (**Q01–Q09**) audit mass/box conservation, spatial clearance, resource mutex conflicts, required operation sequences, rework bounds, and order tail-pallet closure.
- **Single-File Offline HTML Deliverable** — Every verified run exports to one portable, zero-network HTML file containing interactive 2.5D/plan-view playback, KPI cards, equipment utilization bars, shift/batch tables, audit & geometry reports, searchable order details, and full parameter provenance.
- **Strict Workspace & Customer-Data Isolation** — All real engineering projects live under local `workspaces/<project_id>/` (strictly `.gitignore`-excluded), keeping customer drawings and orders completely separate from the open-source toolkit.

## How It Works

```text
DWG/DXF + Excel Orders + Process Spec
        │
        ▼  1. Ingest & Inspect (import_source, parse_sources, inspect_drawing, measure_geometry)
  Millimeter CAD Evidence + Draft IR + Open Questions
        │
        ▼  2. Human-in-the-Loop Confirmation (propose_design / compile_process → confirm_design)
  Frozen Confirmed Revision (versioned design.json)
        │
        ▼  3. Deterministic Simulation (run_simulation / compare_profiles / simulate_exchange)
  Native DES or OpenFlow3D 1.0.0 Trace + Unified Event Stream
        │
        ▼  4. Independent Quality & Geometry Audit (verify_project, run_checks, audit_run)
  Q01–Q09 Pass / Fail / Unverified Evidence + Geometry Binding Report
        │
        ▼  5. Single-File Offline Delivery (deliver_run html-bundle / export_exchange)
  workspaces/<project_id>/cad2sim_offline.html (2.5D/Plan Replay + KPIs + Audits + Orders)
```

## Quick Start

### 1. Install (Python 3.10+ & optional Node.js 20+)

```bash
python -m venv .venv

# Windows PowerShell
.\.venv\Scripts\python.exe -m pip install -e .

# macOS / Linux
.venv/bin/python -m pip install -e .

# Optional: enable binary DWG parsing (@mlightcad/libredwg-web) & OpenFlow3D 1.0.0 engine
npm ci --ignore-scripts
```

### 2. Verify Environment & Explore the 89 Tools

```bash
# Check Python, Node.js, DWG decoder, and OpenFlow3D readiness
python -B -X utf8 -m cad2sim.cli doctor

# List all 89 tools grouped by 11 functional domains
python -B -X utf8 -m cad2sim.cli tool list

# Search tools by keyword (English or Chinese)
python -B -X utf8 -m cad2sim.cli tool find "geometry"

# Inspect full JSON Schema contract for any tool
python -B -X utf8 -m cad2sim.cli tool describe deliver_run

# Call any tool directly (workspace defaults to ./workspaces)
python -B -X utf8 -m cad2sim.cli tool call list_projects --args '{}'
```

### 3. Connect via stdio MCP (Claude Desktop, Claude Code, Codex, Cursor)

Replace `<repo-root>` with your local path to this repository (defaults to `<repo-root>/workspaces`; override with `--dir` or `CAD2SIM_WORKSPACE_DIR`):

```json
{
  "mcpServers": {
    "simbeaver": {
      "command": "<repo-root>/.venv/Scripts/python.exe",
      "args": ["-B", "-X", "utf8", "-m", "cad2sim.cli", "mcp"]
    }
  }
}
```

> On macOS/Linux, set `"command"` to `"<repo-root>/.venv/bin/python"`.

## Unified 89-Tool Surface (11 Domains)

Local project history requires Git and Git LFS. Use `project_init` for a separate repository per project. [Workflow](docs/AI.md#本地工程版本)

Full auto-generated schemas and required arguments are documented in [`docs/TOOLS.md`](docs/TOOLS.md).

| # | Domain | Tools (89 total) | Purpose |
|---:|---|---|---|
| **1** | **Environment & Discovery (6)** | `check_environment`, `find_tools`, `describe_tool`, `list_plugins`, `engine_capabilities`, `list_checks` | Probe runtime dependencies, discover tools, inspect engine & check capabilities |
| **2** | **Workspace & Lifecycle (11)** | `list_projects`, `create_project`, `get_context`, `list_runs`, `project_init`, `project_status`, `project_commit`, `project_history`, `project_diff`, `project_tag`, `project_restore` | Manage isolated projects in `workspaces/`, read context & run history |
| **3** | **Source Ingestion (4)** | `import_source`, `register_source`, `parse_sources`, `read_document` | Import DWG/DXF/XLSX/MD/PPTX sources and generate reviewable drafts |
| **4** | **Drawing & Geometry (7)** | `inspect_drawing`, `inspect_entities`, `locate_labels`, `query_region`, `measure_geometry`, `diff_layouts`, `diff_cad` | Inspect entities/blocks, locate CAD text labels, measure distances, diff CAD revisions |
| **5** | **Ledger & Rules (6)** | `upsert_requirement`, `list_requirements`, `add_question`, `resolve_question`, `resolve_roles`, `validate_rework_rule` | Persist requirements & open questions, map equipment roles, validate rework bounds |
| **6** | **Process & Design (8)** | `plan_routes`, `compile_process`, `propose_design`, `confirm_design`, `compile_scenario`, `list_process_templates`, `describe_process_template`, `apply_process_template` | Split conveyor routes, compile process clauses, stage & confirm frozen design revisions |
| **7** | **Constrained Changes (3)** | `change_propose`, `confirm_change`, `restore_revision` | Scoped parameter/rule/strategy/layout diffs with `allowed_changes` guardrails and revision rollback |
| **8** | **Simulation & Exchange (3)** | `run_simulation`, `compare_profiles`, `simulate_exchange` | Execute Native DES / OpenFlow3D runs, profile comparisons, and pallet-exchange studies |
| **9** | **Quality Audit & Diagnosis (9)** | `verify_project`, `run_checks`, `audit_run`, `audit_exchange`, `diagnose_run`, `get_events`, `trace_load`, `explain_wait`, `inspect_issue` | Independent Q01–Q09 audits, bottleneck & union-wait diagnosis, event traces & root-cause analysis |
| **10** | **Experiments & Optimization (18)** | `list_strategies`, `validate_strategy`, `create_strategy_extension`, `create_experiment`, `propose_candidates`, `run_experiment`, `optimize_experiment`, `compare_experiment`, `deliver_experiment`, `deliver_candidate`, `propose_adoption`, `verify_adopted_run`, `reproduce_candidate`, `experiment_status`, `pause_experiment`, `resume_experiment`, `archive_experiment`, `distill_strategy` | Frozen-snapshot experiments, 6-hook scheduling policies, layered A/B auto-optimization, Pareto selection, offline comparison HTML, adoption drafts, reproduction & capability distillation |
| **11** | **Delivery & Recipes (14)** | `deliver_run`, `compose_report_html`, `check_html_ui`, `export_project`, `export_exchange`, `migrate_deliverables`, `list_capabilities`, `list_recipes`, `run_recipe`, `extract_recipe`, `project_recipes`, `save_recipe`, `review_recipe`, `disable_recipe` | Atomically update pages within the sole root-level `cad2sim_offline.html` & manage declarative recipes |

## End-to-End Agent Playbooks

1. **Conveyor / Routing / Multi-Operation Line** — `check_environment` → `create_project` → `import_source` → `parse_sources` → `inspect_drawing` → `plan_routes` → `compile_process` → `confirm_design` → `run_simulation` → `audit_run` & `run_checks` → `deliver_run(output_format="html-bundle")`.
2. **Depalletizing / Palletizing / AGV Dual-Line Hub** — `create_project` → `import_source` (CAD + Excel orders + process spec) → `read_document` → `inspect_drawing` / `measure_geometry` → `propose_design` → `confirm_design` → `verify_project` → `run_simulation` / `compare_profiles` → `run_checks` → `deliver_run(output_format="html-bundle")`.
3. **Single-Vehicle Multi-Line Pallet Exchange & Charging Study** — `import_source` → `parse_sources` → `locate_labels` → `simulate_exchange` → `audit_exchange(details=true)` → `export_exchange`.
4. **Constrained Parameter Tuning & Rollback** — `get_context` → `change_propose(allowed_changes=[...])` → `confirm_change` → `run_simulation` → `run_checks` (or `restore_revision`).
5. **Read-Only Root-Cause Audit (Zero Re-Run)** — `list_runs` → `run_checks` / `audit_run` → `get_events` + `trace_load` + `explain_wait` + `inspect_issue`.

## Offline HTML Verification Gates

Before delivering a generated HTML report, verify zero network requests and pixel-accurate CAD projection (requires Playwright):

```bash
# Generic offline playback & zero external request check
python scripts/check_offline.py "<path-to-cad2sim_offline.html>"

# Native 2.5D geometry & CAD overlay projection check (<= 0.1 px error)
python cad2sim/quality/check_native_view.py "<path-to-cad2sim_offline.html>"

# Experiment comparison & 2.5D candidate replay view check
python cad2sim/quality/check_compare_view.py "<path-to-cad2sim_offline.html>"

# Single-vehicle pallet-exchange view check
python cad2sim/quality/check_exchange_view.py "<path-to-exchange.html>"
```

## Documentation & Standards

- **Tool Contracts (Auto-Generated)**: [`docs/TOOLS.md`](docs/TOOLS.md)
- **System Architecture**: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- **Evolution & Progress Log**: [`docs/PROGRESS.md`](docs/PROGRESS.md)
- **Agent Deep Guide (Process Clauses & Exchange)**: [`docs/AI.md`](docs/AI.md)
- **Agent Skill Trigger Guide**: [`skills/cad2sim/SKILL.md`](skills/cad2sim/SKILL.md)
- **Engineering Standards**: [`cad-25d.md`](docs/standards/cad-25d.md) · [`tools.md`](docs/standards/tools.md) · [`plugins.md`](docs/standards/plugins.md) · [`quality.md`](docs/standards/quality.md) · [`reuse.md`](docs/standards/reuse.md)
- **AI Crawler Index**: [`llms.txt`](llms.txt)

## Frequently Asked Questions

**How is SimBeaver different from traditional factory simulation software (e.g. FlexSim, Plant Simulation)?**
Traditional discrete-event simulators require manual GUI modeling and proprietary licenses. SimBeaver is a headless, schema-driven local toolkit designed specifically for AI agents to convert real DWG/DXF layouts and spreadsheets into audited 2.5D/3D simulations and single-file offline HTML deliverables.

**Does SimBeaver require a web server, database, or cloud LLM API?**
No. SimBeaver runs 100% locally via CLI or stdio MCP with no resident web server and no built-in LLM API calls—your own AI agent (Claude, Codex, Gemini, etc.) orchestrates the tools directly.

**Can SimBeaver read binary AutoCAD `.dwg` files as well as `.dxf`?**
Yes. `.dxf` files are parsed natively in Python (`ezdxf`), and binary `.dwg` files are decoded locally via Node.js (`@mlightcad/libredwg-web`) after running `npm ci --ignore-scripts`.

**How does SimBeaver prevent AI hallucination in engineering calculations?**
Every layout, parameter, and rule must pass through explicit draft confirmation (`confirm_design`), deterministic kernel simulation, and independent post-run audits (`run_checks` Q01–Q09 + `geometry_check`). Missing evidence returns `unverified` instead of guessing, and any failed audit blocks formal delivery.

**Where are real factory drawings and customer orders stored?**
All user projects live under `workspaces/<project_id>/`, which is ignored by `.gitignore` so real CAD layouts and order files are never accidentally committed to Git.

## License

MIT — see [`pyproject.toml`](pyproject.toml).
