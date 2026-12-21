// One-shot T3 inactive-child cleanup: selects subagent children via t3_thread_list,
// then archives them via t3_thread_read/t3_thread_organize with per-batch receipts.
// Run: node Run-T3Cleanup.cjs <workdir> <receiptPrefix> [apply]
// Requires T3_ACP_MCP_NODE and T3_ACP_MCP_ENTRYPOINT env vars.
const fs = require('fs');
const path = require('path');
const { spawn } = require('child_process');

const EXE = process.env.T3_ACP_MCP_NODE;
const ENTRY = process.env.T3_ACP_MCP_ENTRYPOINT;
const [workdir, prefix, mode] = process.argv.slice(2);
const apply = mode === 'apply';
if (!EXE || !ENTRY || !workdir || !prefix || !/^[A-Za-z0-9_.-]+$/.test(prefix))
  throw new Error('usage: node Run-T3Cleanup.cjs <workdir> <receiptPrefix> [apply] (env T3_ACP_MCP_NODE/ENTRYPOINT required)');
if (!process.env.T3_ACP_MCP_ENDPOINT || !process.env.T3_ACP_MCP_AUTHORIZATION)
  throw new Error('preflight failed: T3_ACP_MCP_ENDPOINT/AUTHORIZATION not set — the acp-mcp-call spawn path only works inside a T3-scheduled run environment; in an interactive T3 thread use the Code Mode direct-tools path instead (see references/usage.md)');
fs.mkdirSync(workdir, { recursive: true });

const STATUSES = ['completed', 'failed', 'interrupted', 'cancelled', 'idle'];
const MIN_AGE = 3 * 3600 * 1000;
const CONC = 12, BATCH = 50;

function call(tool, args) {
  return new Promise((resolve) => {
    const child = spawn(EXE, [ENTRY, 'acp-mcp-call', tool, JSON.stringify(args)], {
      env: { ...process.env, ELECTRON_RUN_AS_NODE: '1' }, windowsHide: true });
    let out = '', err = '';
    child.stdout.on('data', d => out += d);
    child.stderr.on('data', d => err += d);
    child.on('close', () => {
      try { resolve({ ok: true, data: JSON.parse(out.trim()) }); }
      catch { resolve({ ok: false, err: (err || out).slice(-300) }); }
    });
  });
}

function structured(res) {
  const d = res.data;
  return d && (d.structuredContent !== undefined ? d.structuredContent : d);
}

async function select() {
  const rows = [], parents = new Set(), seen = new Set();
  const counts = {};
  let cursor = 0;
  for (;;) {
    const res = await call('t3_thread_list', { allProjects: true, includeSubagents: true, statuses: STATUSES, limit: 100, cursor });
    const data = structured(res);
    if (!data || !Array.isArray(data.threads)) throw new Error('t3_thread_list failed: ' + JSON.stringify(res).slice(0, 300));
    for (const t of data.threads) {
      if (t.relationshipToParent !== 'subagent' || !t.parentThreadId || !STATUSES.includes(t.status)) continue;
      if (seen.has(t.threadId)) continue;
      seen.add(t.threadId);
      rows.push({ threadId: t.threadId, updatedAt: t.updatedAt });
      parents.add(t.parentThreadId);
      counts[t.status] = (counts[t.status] || 0) + 1;
    }
    if (data.nextCursor === null || data.nextCursor === undefined) break;
    cursor = data.nextCursor;
  }
  return { rows, parents: [...parents], counts };
}

function activityMs(t) {
  for (const k of ['lastActivityAt', 'updatedAt', 'createdAt', 'updated_at', 'created_at']) {
    const v = t[k], ms = typeof v === 'number' ? v : Date.parse(v);
    if (Number.isFinite(ms)) return ms;
  }
  return null;
}

async function archiveOne(row, parents) {
  const threadId = row.threadId;
  // Pre-filter on the list snapshot: saves a spawn for too-new threads. This
  // can only defer (a thread crossing 3h during the run waits for the next
  // run); the fresh read below remains the authoritative age/state check.
  const listedAct = activityMs(row);
  if (listedAct !== null && Date.now() - listedAct < MIN_AGE) return { threadId, result: 'too-new' };
  const before = await call('t3_thread_read', { threadId, limit: 1, maxCharsPerItem: 1 });
  const t = structured(before) && structured(before).thread;
  if (!t) return { threadId, result: 'read-failed' };
  if (!parents.has(t.parentThreadId) || t.relationshipToParent !== 'subagent') return { threadId, result: 'scope-mismatch' };
  if (!STATUSES.includes(t.status) || t.activeRunId !== null || t.pendingRequestCount !== 0)
    return { threadId, result: 'active-or-unknown' };
  if (t.archived === true) return { threadId, result: 'already-archived' };
  if (t.archived !== false) return { threadId, result: 'active-or-unknown' };
  const act = activityMs(t);
  if (act === null || Date.now() - act < MIN_AGE) return { threadId, result: 'too-new' };
  if (!apply) return { threadId, result: 'would-archive' };
  const ch = await call('t3_thread_organize', { threadId, action: 'archive' });
  const cd = structured(ch);
  if (!ch.ok || (cd && cd.isError)) return { threadId, result: 'archive-error' };
  const after = await call('t3_thread_read', { threadId, limit: 1, maxCharsPerItem: 1 });
  const t2 = structured(after) && structured(after).thread;
  return { threadId, result: t2 && t2.archived === true ? 'archived' : 'verify-failed' };
}

(async () => {
  const sel = await select();
  const stamp = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14);
  const csv = path.join(workdir, `selection-${stamp}.csv`);
  const meta = path.join(workdir, `selection-meta-${stamp}.json`);
  fs.writeFileSync(csv, 'threadId\n' + sel.rows.map(r => `"${r.threadId}"`).join('\n') + '\n');
  fs.writeFileSync(meta, JSON.stringify({ capturedAt: new Date().toISOString(), selected: sel.rows.length, parents: sel.parents, statuses: sel.counts }, null, 2));
  const parents = new Set(sel.parents);
  const counts = {};
  for (let off = 0; off < sel.rows.length; off += BATCH) {
    const file = path.join(workdir, `${prefix}-${String(off).padStart(4, '0')}.jsonl`);
    if (fs.existsSync(file)) throw new Error('receipt exists: ' + file);
    const batch = sel.rows.slice(off, off + BATCH);
    const results = [];
    for (let i = 0; i < batch.length; i += CONC)
      results.push(...await Promise.all(batch.slice(i, i + CONC).map(r => archiveOne(r, parents))));
    fs.writeFileSync(file, results.map(r => JSON.stringify(r)).join('\n') + '\n');
    for (const r of results) counts[r.result] = (counts[r.result] || 0) + 1;
    console.log(JSON.stringify({ processed: off + batch.length, total: sel.rows.length, counts }));
  }
  console.log(JSON.stringify({ done: true, selected: sel.rows.length, apply, counts, csv, meta }));
})().catch(e => { console.error(e); process.exit(1); });
