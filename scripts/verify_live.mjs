// Runs the live feed engine (assets/live-core.js, the same file the page uses) for a number of minutes with
// the page's own polling settings and writes every event it emitted to a file. scripts/verify_live.py then
// reads the same block range again with separate code and compares.
// Usage: node scripts/verify_live.mjs [minutes=15] [out=state/live_run.json]
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { createFeed } from '../assets/live-core.js';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const minutes = Number(process.argv[2] || 15);
const out = process.argv[3] || join(root, 'state', 'live_run.json');
const reg = JSON.parse(readFileSync(join(root, 'data', 'live.json'), 'utf8'));
const events = [], states = [], keys = new Set();
let dup = 0;
const feed = createFeed(reg, {
  backfill: 0,
  onEvents(batch, r) {
    for (const e of batch) {
      if (keys.has(e.key)) dup++;
      keys.add(e.key);
      events.push({ block: e.block, li: e.li, ver: e.ver, kind: e.kind, pool: e.pool, raw0: e.raw0 ?? null, raw1: e.raw1 ?? null, a0: e.a0, a1: e.a1, usd: e.usd, trader: e.trader, tx: e.tx, ts: e.ts });
    }
    if (batch.length) console.log(new Date().toISOString().slice(11, 19), `blocks ${r.from}-${r.to}: ${batch.length} events (total ${events.length})`);
  },
  onState(s, i) { if (s !== 'live') { states.push({ t: Date.now(), s, ...i }); console.log('state:', s, i.error || ''); } },
});
const t0 = Date.now();
feed.start();
setTimeout(() => {
  feed.stop();
  const s = feed.stats;
  const res = { started: new Date(t0).toISOString(), minutes, from_block: s.first, to_block: (s.next || s.first) - 1, polls: s.polls, errors: s.errors, logs_seen: s.logs,
    events: events.length, repeated: dup, new_pools: s.newPools, gaps: s.gaps, states, registry_block: reg.as_of_block, rows: events };
  writeFileSync(out, JSON.stringify(res));
  console.log(`done: blocks ${res.from_block}-${res.to_block}, ${res.polls} polls, ${res.events} events, ${dup} repeated, ${s.errors} errors, gaps ${s.gaps.length}`);
  process.exit(0);
}, minutes * 60000);
