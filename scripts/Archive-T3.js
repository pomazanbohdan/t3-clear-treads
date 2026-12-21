// Run inside functions.exec with `options` in scope; tools are provided by that runtime.
(async () => {
  const { csvPath, rows: inputRows, receiptPrefix, start, count, parentIds, concurrency = 12, batchSize = 50, apply = false } = options;
  if (typeof apply !== 'boolean' || !Number.isInteger(start) || start < 0 || !Number.isInteger(count) || count < 1 || !Number.isInteger(concurrency) || concurrency < 1 || concurrency > 20 || !Number.isInteger(batchSize) || batchSize < 1 || batchSize > 100 || !Array.isArray(parentIds) || !parentIds.length || !/^[A-Za-z0-9_.-]+$/.test(receiptPrefix)) throw Error('Invalid options');
  let rows;
  if (Array.isArray(inputRows) && csvPath === undefined) {
    rows = inputRows.slice(start, start + count).map(row => ({threadId: row.threadId}));
  } else {
    if (inputRows !== undefined || typeof csvPath !== 'string' || !/^[A-Za-z0-9_ .:\\\/-]+$/.test(csvPath)) throw Error('Invalid selection');
    const src = await tools.exec_command({cmd: `$items = @(Import-Csv -LiteralPath '${csvPath}' | Select-Object -Skip ${start} -First ${count} threadId); ConvertTo-Json -InputObject $items -Compress`, max_output_tokens: 100000});
    const marker = src.output.indexOf('[{"threadId"');
    if (src.exit_code !== 0 || marker < 0) throw Error('Cannot read complete input');
    rows = JSON.parse(src.output.slice(marker));
  }
  if (!rows.length) throw Error('No input rows');
  if (rows.some(x => typeof x.threadId !== 'string' || !/^[\x20-\x7e]+$/.test(x.threadId))) throw Error('Invalid thread ID');
  if (new Set(rows.map(x => x.threadId)).size !== rows.length) throw Error('Duplicate thread IDs');
  const parents = new Set(parentIds);
  const minAgeMs = 3 * 60 * 60 * 1000, now = Date.now();
  function activityMs(t) {
    for (const key of ['lastActivityAt', 'updatedAt', 'createdAt', 'updated_at', 'created_at']) {
      const value = t[key], ms = typeof value === 'number' ? value : Date.parse(value);
      if (Number.isFinite(ms)) return ms;
    }
    return null;
  }
  const counts = {};
  const chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  function base64(s) {
    let out = '';
    for (let i = 0; i < s.length; i += 3) {
      const n = (s.charCodeAt(i) << 16) | ((s.charCodeAt(i + 1) || 0) << 8) | (s.charCodeAt(i + 2) || 0);
      out += chars[n >> 18] + chars[(n >> 12) & 63] + (i + 1 < s.length ? chars[(n >> 6) & 63] : '=') + (i + 2 < s.length ? chars[n & 63] : '=');
    }
    return out;
  }
  async function archive({threadId}) {
    try {
      const before = await tools.mcp__t3_code__t3_thread_read({threadId, limit: 1, maxCharsPerItem: 1});
      const t = before.structuredContent?.thread;
      if (!t) return {threadId, result: 'read-failed'};
      if (!parents.has(t.parentThreadId) || t.relationshipToParent !== 'subagent') return {threadId, result: 'scope-mismatch'};
      if (!['completed', 'failed', 'interrupted', 'cancelled', 'idle'].includes(t.status) || t.activeRunId !== null || t.pendingRequestCount !== 0) return {threadId, result: 'active-or-unknown'};
      if (t.archived === true) return {threadId, result: 'already-archived'};
      if (t.archived !== false) return {threadId, result: 'active-or-unknown'};
      const activity = activityMs(t);
      if (activity === null || now - activity < minAgeMs) return {threadId, result: 'too-new'};
      if (!apply) return {threadId, result: 'would-archive'};
      const change = await tools.mcp__t3_code__t3_thread_organize({threadId, action: 'archive'});
      if (change.isError) return {threadId, result: 'archive-error'};
      const after = await tools.mcp__t3_code__t3_thread_read({threadId, limit: 1, maxCharsPerItem: 1});
      return {threadId, result: after.structuredContent?.thread?.archived === true ? 'archived' : 'verify-failed'};
    } catch { return {threadId, result: 'exception'}; }
  }
  for (let offset = 0; offset < rows.length; offset += batchSize) {
    const filename = `${receiptPrefix}-${String(start + offset).padStart(4, '0')}.json`;
    const reserve = await tools.exec_command({cmd: `$f = [IO.File]::Open('${filename}', [IO.FileMode]::CreateNew, [IO.FileAccess]::Write); $f.Dispose()`});
    if (reserve.exit_code !== 0) throw Error(`Receipt exists or cannot be created: ${filename}`);
    const batch = rows.slice(offset, offset + batchSize), results = [];
    for (let i = 0; i < batch.length; i += concurrency) results.push(...await Promise.all(batch.slice(i, i + concurrency).map(archive)));
    const data = base64(JSON.stringify(results));
    const write = await tools.exec_command({cmd: `[IO.File]::WriteAllBytes('${filename}',[Convert]::FromBase64String('${data}'))`});
    if (write.exit_code !== 0) throw Error(`Receipt write failed: ${filename}`);
    for (const r of results) counts[r.result] = (counts[r.result] || 0) + 1;
    if (results.some(r => ['read-failed', 'scope-mismatch', 'archive-error', 'verify-failed', 'exception'].includes(r.result))) throw Error(`Stopped after ${filename}; inspect receipt`);
    notify(JSON.stringify({processed: start + offset + batch.length, counts}));
  }
  return {processed: rows.length, counts};
})()
