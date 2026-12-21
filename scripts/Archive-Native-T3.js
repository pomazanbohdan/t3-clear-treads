// Run inside functions.exec with `options` in scope and T3 tools available.
(async () => {
  const { manifestPath, receiptPrefix, python, worker, database, nativeDatabase = database, provider, start = 0, count, batchSize = 20, apply = false } = options;
  const safePath = /^[A-Za-z0-9_ .:\\\/-]+$/;
  if (typeof apply !== 'boolean' || ![manifestPath, python, worker, database, nativeDatabase].every(x => typeof x === 'string' && safePath.test(x)) || !['opencode','codex'].includes(provider) || !/^[A-Za-z0-9_.-]+$/.test(receiptPrefix) || !Number.isInteger(start) || start < 0 || !Number.isInteger(count) || count < 1 || !Number.isInteger(batchSize) || batchSize < 1 || batchSize > 20) throw Error('Invalid options');
  const input = await tools.exec_command({cmd: `$all = Get-Content -Raw -LiteralPath '${manifestPath}' | ConvertFrom-Json; $items = @($all | Where-Object { $_.provider -eq '${provider}' -and $_.nativeDriver -eq '${provider}' -and $_.result -eq 'bound' } | Select-Object -Skip ${start} -First ${count} threadId,nativeId,rootThreadId,rootNativeId,depth,subtree); ConvertTo-Json -InputObject $items -Compress`, max_output_tokens: 100000});
  const begin = input.output.indexOf('[{"threadId"');
  if (input.exit_code !== 0 || begin < 0) throw Error('Cannot read manifest');
  const rows = JSON.parse(input.output.slice(begin));
  const validId = provider === 'opencode' ? /^ses_[A-Za-z0-9]+$/ : /^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$/;
  const roots = rows.filter(r => !r.subtree);
  if (!rows.length || new Set(roots.map(r => r.threadId)).size !== roots.length || new Set(rows.map(r => r.nativeId)).size !== rows.length || rows.some(r => !/^[A-Za-z0-9_:%.\-]+$/.test(r.threadId) || !validId.test(r.nativeId) || (r.subtree && (!validId.test(r.rootNativeId || '') || r.threadId !== r.rootThreadId)))) throw Error('Invalid or duplicate binding');
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  function base64(s) { let out = ''; for (let i=0;i<s.length;i+=3) { const n=(s.charCodeAt(i)<<16)|((s.charCodeAt(i+1)||0)<<8)|(s.charCodeAt(i+2)||0); out+=alphabet[n>>18]+alphabet[(n>>12)&63]+(i+1<s.length?alphabet[(n>>6)&63]:'=')+(i+2<s.length?alphabet[n&63]:'='); } return out; }
  const minAgeMs = 3 * 60 * 60 * 1000, now = Date.now();
  function activityMs(t) {
    for (const key of ['lastActivityAt', 'updatedAt', 'createdAt', 'updated_at', 'created_at']) {
      const value = t[key], ms = typeof value === 'number' ? value : Date.parse(value);
      if (Number.isFinite(ms)) return ms;
    }
    return null;
  }
  async function check(row) {
    try {
      const read = await tools.mcp__t3_code__t3_thread_read({threadId:row.threadId,limit:1,maxCharsPerItem:1});
      const t = read.structuredContent?.thread;
      const activity = t ? activityMs(t) : null;
      const eligible = !!t && t.relationshipToParent === 'subagent' && t.archived === true && ['completed','failed','interrupted','cancelled','idle'].includes(t.status) && t.activeRunId === null && t.pendingRequestCount === 0 && activity !== null && now - activity >= minAgeMs;
      return {...row,eligible};
    } catch { return {...row,eligible:false}; }
  }
  const counts = {};
  for (let offset=0; offset<rows.length; offset+=batchSize) {
    const group=rows.slice(offset,offset+batchSize), batch=[];
    for (let i=0; i<group.length; i+=5) batch.push(...await Promise.all(group.slice(i,i+5).map(check)));
    const name=`${receiptPrefix}-${String(start+offset).padStart(4,'0')}.jsonl`, data=base64(JSON.stringify(batch));
    let run=await tools.exec_command({cmd:`& '${python}' '${worker}' '${data}' '${database}' '${name}' '${nativeDatabase}' '${apply ? 'apply' : 'preview'}'`,yield_time_ms:120000,max_output_tokens:1000});
    let output=run.output;
    for (let wait=0; run.session_id && wait<18; wait++) {
      if (wait%6===0) notify(`Waiting for ${name}`);
      run=await tools.write_stdin({session_id:run.session_id,chars:'',yield_time_ms:10000,max_output_tokens:1000});
      output+=run.output;
    }
    if (run.session_id) throw Error(`Worker still running: ${name}; session ${run.session_id}`);
    const line=output.split(/\r?\n/).find(x => x.startsWith('{"count"'));
    const summary=line ? JSON.parse(line) : null;
    if (run.exit_code !== 0 || !summary || summary.count !== batch.length) throw Error(`Stopped at ${name}; exit ${run.exit_code}; summary ${summary ? summary.count : 'missing'}; inspect receipt and worker`);
    for (const [key,n] of Object.entries(summary.counts)) counts[key]=(counts[key]||0)+n;
    if ((offset+batch.length)%25===0 || offset+batch.length===rows.length) notify(JSON.stringify({processed:start+offset+batch.length,counts}));
  }
  return {processed:rows.length,counts};
})()
