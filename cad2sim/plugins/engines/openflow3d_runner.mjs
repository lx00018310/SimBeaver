#!/usr/bin/env node
/**
 * CAD2Sim OpenFlow3D 1.0.0 Runner
 * Executes pinned local openflow3d package without requiring global installation.
 * Commands:
 *   node openflow3d_runner.mjs run <scenario.json> [--seed 1] [--duration 60]
 *   node openflow3d_runner.mjs compare <a.json> <b.json> [--seed 1] [--duration 60]
 *   node openflow3d_runner.mjs build_html <scenario.json> <out.html> [--title "..."]
 */
import { readFileSync, existsSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';
import {
  VERSION,
  validateScenario,
  staticChecks,
  historyCSV,
  summarizeStates,
  recordStates,
  summary,
  Simulation,
  buildScenario,
} from 'openflow3d';
import { FlowMonitor, conservation, sanityChecks, diffScenarios } from 'openflow3d/ai';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const REPO_ROOT = resolve(__dirname, '..', '..', '..');
const OF3D_BIN = resolve(REPO_ROOT, 'node_modules', 'openflow3d', 'bin', 'openflow3d.mjs');

function parseFlag(args, flag, fallback = undefined) {
  const idx = args.indexOf(flag);
  if (idx >= 0 && idx + 1 < args.length) return args[idx + 1];
  return fallback;
}

function parseCsvRows(csvText) {
  const lines = String(csvText || '').trim().split(/\r?\n/).filter(Boolean);
  if (lines.length < 2) return [];
  const headers = lines[0].split(',').map((h) => h.trim());
  const rows = [];
  for (let i = 1; i < lines.length; i++) {
    const cols = lines[i].split(',');
    const row = {};
    for (let j = 0; j < headers.length; j++) {
      const val = (cols[j] ?? '').trim();
      const num = Number(val);
      row[headers[j]] = val !== '' && Number.isFinite(num) ? num : val;
    }
    rows.push(row);
  }
  return rows;
}

function runOne(scenario, seed, durationOverride) {
  const valIssues = validateScenario(scenario) || [];
  const staticIssues = staticChecks(scenario) || [];
  if (valIssues.length > 0) {
    return {
      status: 'failed',
      engine_version: VERSION,
      validation_issues: valIssues,
      static_issues: staticIssues,
      openflow_check: { status: 'fail', issues: valIssues },
    };
  }

  const dur = durationOverride ?? scenario.duration ?? 60;
  const dt = scenario.dt ?? 0.01;
  const sim = new Simulation({ seed, dt, recordHistory: true });
  const built = buildScenario(sim, scenario);
  const monitor = new FlowMonitor(sim);
  const stateRec = recordStates(sim);
  const source = scenario.nodes.find(n => n.id === 'src_in' && n.type === 'source');
  const delivered = built.kpis.find(k => k.name === '已交接箱数');
  if (source?.limit && delivered && scenario.nodes.filter(n => n.type === 'source').length === 1) {
    while (sim.time + dt / 2 < dur && delivered.value(sim) < source.limit) sim.step();
    sim.run(0);
  } else {
    sim.run(dur);
  }

  const kpis = Object.fromEntries(built.kpis.map((k) => [k.name, k.value(sim)]));
  const cons = conservation(sim);
  const sanity = sanityChecks(sim, monitor, kpis) || [];
  const histText = historyCSV(sim);
  const historyRows = parseCsvRows(histText);
  const simSummary = summary(sim);

  let stateSummary = {};
  try {
    stateSummary = summarizeStates(stateRec.log()) || {};
  } catch {
    stateSummary = {};
  }

  const hasFail =
    staticIssues.some((x) => x.severity === 'error' || x.status === 'fail') ||
    sanity.some((x) => x.status === 'fail') ||
    (cons && cons.ok === false);
  const hasWarn =
    staticIssues.some((x) => x.severity === 'warn' || x.status === 'warn') ||
    sanity.some((x) => x.status === 'warn');

  return {
    status: 'ok',
    engine: 'engine-openflow3d',
    engine_version: VERSION,
    seed,
    duration_s: Number(sim.time.toFixed(6)),
    kpis,
    summary: simSummary,
    conservation: cons,
    validation_issues: valIssues,
    static_issues: staticIssues,
    sanity_checks: sanity,
    openflow_check: {
      status: hasFail ? 'fail' : hasWarn ? 'warn' : 'pass',
      static_count: staticIssues.length,
      sanity_count: sanity.length,
    },
    history_rows: historyRows,
    state_summary: stateSummary,
  };
}

const args = process.argv.slice(2);
const cmd = args[0];

try {
  if (cmd === 'run') {
    const file = args[1];
    const seed = Number(parseFlag(args, '--seed', '1'));
    const durFlag = parseFlag(args, '--duration', undefined);
    const dur = durFlag !== undefined ? Number(durFlag) : undefined;
    const scenario = JSON.parse(readFileSync(file, 'utf8'));
    const out = runOne(scenario, seed, dur);
    process.stdout.write(JSON.stringify(out));
    process.exit(0);
  } else if (cmd === 'compare') {
    const fileA = args[1];
    const fileB = args[2];
    const seed = Number(parseFlag(args, '--seed', '1'));
    const durFlag = parseFlag(args, '--duration', undefined);
    const dur = durFlag !== undefined ? Number(durFlag) : undefined;
    const scA = JSON.parse(readFileSync(fileA, 'utf8'));
    const scB = JSON.parse(readFileSync(fileB, 'utf8'));
    const structural = diffScenarios(scA, scB);
    const runA = runOne(scA, seed, dur);
    const runB = runOne(scB, seed, dur);
    process.stdout.write(
      JSON.stringify({
        status: 'ok',
        engine_version: VERSION,
        structural_diff: structural,
        run_a: runA,
        run_b: runB,
      })
    );
    process.exit(0);
  } else if (cmd === 'build_html') {
    const file = args[1];
    const outHtml = args[2];
    const title = parseFlag(args, '--title', 'CAD2Sim OpenFlow3D 仿真');
    if (!existsSync(OF3D_BIN)) {
      process.stdout.write(JSON.stringify({ status: 'failed', error: `Missing ${OF3D_BIN}` }));
      process.exit(1);
    }
    const res = spawnSync(
      process.execPath,
      [OF3D_BIN, 'build', file, '-o', outHtml, '--title', title, '--budget', '8192'],
      { encoding: 'utf8', timeout: 60000 }
    );
    process.stdout.write(
      JSON.stringify({
        status: res.status === 0 && existsSync(outHtml) ? 'ok' : 'failed',
        exit_code: res.status,
        output_path: outHtml,
        stdout: res.stdout,
        stderr: res.stderr,
      })
    );
    process.exit(res.status === 0 ? 0 : 1);
  } else {
    process.stdout.write(JSON.stringify({ status: 'failed', error: `Unknown command: ${cmd}` }));
    process.exit(2);
  }
} catch (err) {
  process.stdout.write(
    JSON.stringify({
      status: 'failed',
      error: err instanceof Error ? err.message : String(err),
    })
  );
  process.exit(1);
}
