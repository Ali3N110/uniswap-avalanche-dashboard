// Live feed engine. No DOM in here, so the same code runs in the browser and in the Node check
// (scripts/verify_live.mjs). It reads new blocks from the public C-Chain RPC with eth_getLogs, keeps only
// logs emitted by Uniswap contracts (pool registry from data/live.json plus pools created while it runs)
// and decodes them. Everything it shows is provisional; the 6-hourly pipeline is the record.

export const NATIVE = '0x0000000000000000000000000000000000000000';
const WAVAX = '0xb31f66aa3c1e785363f0875a1b74e27b85fd66c7';
const KEYS = ['v3_swap', 'v3_mint', 'v3_burn', 'v2_swap', 'v2_mint', 'v2_burn', 'v4_swap', 'v4_modify', 'v3_created', 'v2_created', 'v4_init'];
const hex = n => '0x' + n.toString(16);
const words = d => { const h = d.startsWith('0x') ? d.slice(2) : d; const o = []; for (let i = 0; i < h.length; i += 64) o.push(h.slice(i, i + 64)); return o; };
const U = w => BigInt('0x' + w);
const S = w => BigInt.asIntN(256, BigInt('0x' + w));
const addr = w => '0x' + w.slice(-40).toLowerCase();
const PRIO = { stable: 0, avax: 1, btc: 2, eth: 3, lst: 4, fx: 5 };

export function cleanSymbol(s, fallback) {
  const t = String(s || '').replace(/[^\x20-\x7e]/g, '').trim().slice(0, 16);
  return t || fallback;
}
function abiString(hexData) {
  try {
    const h = hexData.slice(2);
    if (h.length === 64) return bytesText(h);                      // bytes32 symbol
    const len = parseInt(h.slice(64, 128), 16);
    if (!(len >= 0 && len <= 64)) return '';
    return bytesText(h.slice(128, 128 + len * 2));
  } catch (e) { return ''; }
}
function bytesText(h) { let s = ''; for (let i = 0; i + 1 < h.length; i += 2) { const c = parseInt(h.slice(i, i + 2), 16); if (c) s += String.fromCharCode(c); } return s; }

export function createFeed(reg, opts = {}) {
  const fetchImpl = opts.fetch || globalThis.fetch.bind(globalThis);
  const url = opts.rpc || reg.rpc;
  const interval = opts.interval || 12000, lag = opts.lag == null ? 3 : opts.lag, backfill = opts.backfill == null ? 40 : opts.backfill;
  const maxSpan = 100, maxCatchUp = opts.maxCatchUp || 600;
  const T = reg.topics, topicList = KEYS.map(k => T[k]);
  const C = reg.contracts;
  const pools = reg.pools;                         // id -> [ver, name, t0, t1, d0, d1, fee]
  const prices = { ...reg.prices }, trusted = reg.trusted, syms = { ...reg.syms };
  const sqrt4 = { ...(reg.v4_sqrtp || {}) };       // v4 pool id -> sqrtPriceX96 as decimal string
  const dec = { [NATIVE]: 18 };
  for (const p of Object.values(pools)) { dec[p[2]] = p[4]; dec[p[3]] = p[5]; }
  syms[NATIVE] = 'AVAX';
  if (prices[WAVAX] && !prices[NATIVE]) prices[NATIVE] = prices[WAVAX];
  const stats = { polls: 0, logs: 0, events: 0, errors: 0, head: null, next: null, first: null, lastOk: null, newPools: 0, gaps: [] };
  const seen = new Set(), seenQ = [], blockTs = new Map();
  let id = 0, next = opts.fromBlock == null ? null : opts.fromBlock, head = null, timer = null, running = false, busy = false, fails = 0;

  async function rpc(calls, soft) {
    const body = calls.map(([method, params]) => ({ jsonrpc: '2.0', id: ++id, method, params }));
    const ctl = new AbortController(), t = setTimeout(() => ctl.abort(), 20000);
    try {
      const r = await fetchImpl(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body.length === 1 ? body[0] : body), signal: ctl.signal });
      if (!r.ok) throw new Error('RPC answered HTTP ' + r.status);
      const j = await r.json(), by = new Map((Array.isArray(j) ? j : [j]).map(x => [x.id, x]));
      return body.map(b => {
        const x = by.get(b.id);
        if (!x || x.error || x.result === undefined) { if (soft) return null; throw new Error(x && x.error ? 'RPC error: ' + x.error.message : 'RPC sent no result'); }
        return x.result;
      });
    } catch (e) { throw e.name === 'AbortError' ? new Error('RPC timed out') : e; } finally { clearTimeout(t); }
  }

  const sym = a => syms[a] || a.slice(0, 6) + '\u2026' + a.slice(-4);
  const amt = (raw, token) => dec[token] == null ? null : Number(raw) / 10 ** dec[token];
  function quote(p) {                                  // index of the quote token, or -1 when neither is trusted
    const k0 = trusted[p[2]], k1 = trusted[p[3]];
    if (!k0 && !k1) return -1;
    if (!k1) return 0;
    if (!k0) return 1;
    return PRIO[k0] <= PRIO[k1] ? 0 : 1;
  }
  function usdOf(p, a0, a1, bothSides) {
    const p0 = prices[p[2]], p1 = prices[p[3]];
    if (bothSides) {
      if ((a0 && p0 == null) && (a1 && p1 == null)) return null;
      const v = (a0 != null && p0 != null ? Math.abs(a0) * p0 : 0) + (a1 != null && p1 != null ? Math.abs(a1) * p1 : 0);
      return (a0 != null && p0 != null) || (a1 != null && p1 != null) ? v : null;
    }
    const q = quote(p);
    if (q === 0 && a0 != null && p0 != null) return Math.abs(a0) * p0;
    if (q === 1 && a1 != null && p1 != null) return Math.abs(a1) * p1;
    if (a0 != null && p0 != null) return Math.abs(a0) * p0;
    if (a1 != null && p1 != null) return Math.abs(a1) * p1;
    return null;
  }
  function learnPrice(p, a0, a1) {                     // a stable against a trusted token in a v3 pool moves the live price
    if (p[0] !== 3 || a0 == null || a1 == null || !a0 || !a1) return;
    const k0 = trusted[p[2]], k1 = trusted[p[3]];
    let st, ot, other;
    if (k0 === 'stable' && k1 && k1 !== 'stable') { st = Math.abs(a0); ot = Math.abs(a1); other = p[3]; }
    else if (k1 === 'stable' && k0 && k0 !== 'stable') { st = Math.abs(a1); ot = Math.abs(a0); other = p[2]; }
    else return;
    if (st < 200) return;
    const px = st / ot, old = prices[other];
    if (old && Math.abs(px / old - 1) > 0.2) return;   // ignore a print far from the last known price
    prices[other] = px;
    if (other === WAVAX) prices[NATIVE] = px;
  }
  function v4Amounts(pid, tl, tu, liq) {
    const sp = sqrt4[pid];
    if (!sp) return [null, null];
    const s = Number(BigInt(sp)) / 2 ** 96, a = Math.pow(1.0001, tl / 2), b = Math.pow(1.0001, tu / 2), L = Number(liq < 0n ? -liq : liq);
    if (s <= a) return [L * (1 / a - 1 / b), 0];
    if (s < b) return [L * (1 / s - 1 / b), L * (s - a)];
    return [0, L * (b - a)];
  }

  async function tokenMeta(tokens) {
    const need = [...new Set(tokens)].filter(t => t !== NATIVE && dec[t] === undefined);
    for (let i = 0; i < need.length; i += 20) {
      const part = need.slice(i, i + 20);
      const res = await rpc(part.flatMap(t => [['eth_call', [{ to: t, data: '0x313ce567' }, 'latest']], ['eth_call', [{ to: t, data: '0x95d89b41' }, 'latest']]]), true);
      part.forEach((t, k) => {
        const d = res[2 * k], s = res[2 * k + 1];
        const n = d && d.length >= 66 ? parseInt(d.slice(2), 16) : NaN;
        dec[t] = n >= 0 && n <= 36 ? n : null;
        if (!syms[t]) syms[t] = cleanSymbol(s && s.length > 2 ? abiString(s) : '', t.slice(0, 6) + '\u2026' + t.slice(-4));
      });
    }
  }
  async function register(logs) {                      // pools created in this batch, accepted only from the Uniswap contracts
    const fresh = [];
    for (const l of logs) {
      const t = l.topics, a = l.address.toLowerCase(), w = words(l.data);
      if (t[0] === T.v3_created && a === C.v3_factory && t.length === 4 && w.length === 2) fresh.push([addr(w[1]), 3, addr(t[1]), addr(t[2]), Number(U(t[3].slice(2)))]);
      else if (t[0] === T.v2_created && a === C.v2_factory && t.length === 3 && w.length === 2) fresh.push([addr(w[0]), 2, addr(t[1]), addr(t[2]), 3000]);
      else if (t[0] === T.v4_init && a === C.v4_pool_manager && t.length === 4 && w.length === 5) {
        const pid = t[1].toLowerCase();
        fresh.push([pid, 4, addr(t[2]), addr(t[3]), Number(U(w[0]))]);
        sqrt4[pid] = U(w[3]).toString();
      }
    }
    const add = fresh.filter(f => !pools[f[0]]);
    if (!add.length) return;
    await tokenMeta(add.flatMap(f => [f[2], f[3]]));
    for (const [pid, ver, t0, t1, fee] of add) {
      const dyn = ver === 4 && fee === 0x800000;
      pools[pid] = [ver, `${sym(t0)}/${sym(t1)} ${dyn ? 'dynamic' : fee / 10000 + '%'}`, t0, t1, dec[t0], dec[t1], fee];
      stats.newPools++;
    }
  }

  function decode(l) {
    const t = l.topics, t0 = t[0], w = words(l.data), a = l.address.toLowerCase();
    const base = { block: parseInt(l.blockNumber, 16), li: parseInt(l.logIndex, 16), tx: l.transactionHash.toLowerCase() };
    let pid = a, p = pools[a], kind, r0, r1;
    if (t0 === T.v4_swap || t0 === T.v4_modify) {
      if (a !== C.v4_pool_manager) return null;
      pid = t[1].toLowerCase(); p = pools[pid];
      if (!p || p[0] !== 4) return null;
      if (t0 === T.v4_swap) {
        if (t.length !== 3 || w.length !== 6) return null;
        kind = 'swap'; r0 = -S(w[0]); r1 = -S(w[1]);
        sqrt4[pid] = U(w[2]).toString();
        base.fee = Number(U(w[5]));
      } else {
        if (t.length !== 3 || w.length !== 4) return null;
        const dl = S(w[2]);
        if (dl === 0n) return null;                    // fee collection only, no liquidity change
        kind = dl > 0n ? 'add' : 'remove';
        const [x0, x1] = v4Amounts(pid, Number(S(w[0])), Number(S(w[1])), dl);
        const f0 = x0 == null || dec[p[2]] == null ? null : x0 / 10 ** dec[p[2]], f1 = x1 == null || dec[p[3]] == null ? null : x1 / 10 ** dec[p[3]];
        return { ...base, ver: 4, kind, pool: pid, name: p[1], sym0: sym(p[2]), sym1: sym(p[3]), a0: f0, a1: f1, usd: usdOf(p, f0, f1, true), computed: true };
      }
    } else {
      if (!p) return null;
      if (t0 === T.v3_swap) { if (p[0] !== 3 || t.length !== 3 || w.length !== 5) return null; kind = 'swap'; r0 = S(w[0]); r1 = S(w[1]); }
      else if (t0 === T.v3_mint) { if (p[0] !== 3 || t.length !== 4 || w.length !== 4) return null; kind = 'add'; r0 = U(w[2]); r1 = U(w[3]); }
      else if (t0 === T.v3_burn) { if (p[0] !== 3 || t.length !== 4 || w.length !== 3) return null; if (U(w[0]) === 0n) return null; kind = 'remove'; r0 = U(w[1]); r1 = U(w[2]); }
      else if (t0 === T.v2_swap) { if (p[0] !== 2 || t.length !== 3 || w.length !== 4) return null; kind = 'swap'; r0 = U(w[0]) - U(w[2]); r1 = U(w[1]) - U(w[3]); }
      else if (t0 === T.v2_mint) { if (p[0] !== 2 || t.length !== 2 || w.length !== 2) return null; kind = 'add'; r0 = U(w[0]); r1 = U(w[1]); }
      else if (t0 === T.v2_burn) { if (p[0] !== 2 || t.length !== 3 || w.length !== 2) return null; kind = 'remove'; r0 = U(w[0]); r1 = U(w[1]); }
      else return null;
    }
    const a0 = amt(r0, p[2]), a1 = amt(r1, p[3]);
    const ev = { ...base, ver: p[0], kind, pool: pid, name: p[1], sym0: sym(p[2]), sym1: sym(p[3]), a0, a1, raw0: r0.toString(), raw1: r1.toString() };
    if (kind === 'swap') {
      learnPrice(p, a0, a1);
      ev.usd = usdOf(p, a0, a1, false);
      const q = quote(p), bi = q === 0 ? 1 : 0, b = bi === 0 ? a0 : a1;   // base token: the one that is not the quote
      ev.base = bi === 0 ? ev.sym0 : ev.sym1;
      ev.side = b == null ? '' : b < 0 ? 'buy' : 'sell';                   // the pool paid out the base token: a buy
    } else ev.usd = usdOf(p, a0, a1, true);
    return ev;
  }

  async function enrich(events) {
    const blocks = [...new Set(events.map(e => e.block))].filter(b => !blockTs.has(b));
    const txs = [...new Set(events.map(e => e.tx))];
    const calls = [...blocks.map(b => ['eth_getBlockByNumber', [hex(b), false]]), ...txs.map(h => ['eth_getTransactionByHash', [h]])];
    const out = [];
    for (let i = 0; i < calls.length; i += 40) out.push(...await rpc(calls.slice(i, i + 40)));
    blocks.forEach((b, i) => { if (!out[i]) throw new Error('block ' + b + ' not served yet'); blockTs.set(b, parseInt(out[i].timestamp, 16)); });
    const from = new Map();
    txs.forEach((h, i) => { const x = out[blocks.length + i]; if (!x) throw new Error('transaction not served yet'); from.set(h, [x.from.toLowerCase(), x.to ? x.to.toLowerCase() : null]); });
    for (const e of events) { e.ts = blockTs.get(e.block); [e.trader, e.txto] = from.get(e.tx); }
    if (blockTs.size > 4000) for (const k of [...blockTs.keys()].slice(0, 2000)) blockTs.delete(k);
  }

  // One poll: read [next, head - lag] (at most 100 blocks), decode, enrich, hand over, then move the cursor.
  // The cursor only moves after everything succeeded, so a failed poll is repeated and nothing is skipped.
  async function step() {
    if (head == null || next == null || next > head - lag) head = parseInt((await rpc([['eth_blockNumber', []]]))[0], 16);
    const target = head - lag;
    if (next == null) next = Math.max(0, target - backfill);
    if (target - next > maxCatchUp) {
      const gap = { from: next, to: target - backfill - 1 };
      stats.gaps.push(gap);
      next = target - backfill;
      if (opts.onGap) opts.onGap(gap);
    }
    if (stats.first == null) stats.first = next;
    if (next > target) {
      stats.head = head; stats.polls++; stats.lastOk = Date.now();
      return { done: true, events: 0 };
    }
    const from = next, to = Math.min(target, from + maxSpan - 1);
    // the block number is asked in the same request, so the node that answers is known to have block `to`
    const [logs, nodeHead] = await rpc([['eth_getLogs', [{ fromBlock: hex(from), toBlock: hex(to), topics: [topicList] }]], ['eth_blockNumber', []]]);
    const nh = parseInt(nodeHead, 16);
    if (nh < to) throw new Error('node is behind, retrying');
    await register(logs);
    const events = [];
    for (const l of logs) {
      if (l.removed) continue;
      const e = decode(l);
      if (!e) continue;
      e.key = e.block + ':' + e.li;
      if (seen.has(e.key)) continue;
      events.push(e);
    }
    events.sort((x, y) => x.block - y.block || x.li - y.li);
    if (events.length) await enrich(events);
    for (const e of events) { seen.add(e.key); seenQ.push(e.key); }
    while (seenQ.length > 30000) seen.delete(seenQ.shift());
    next = to + 1; head = Math.max(head, nh);
    stats.polls++; stats.logs += logs.length; stats.events += events.length; stats.head = head; stats.next = next; stats.lastOk = Date.now();
    if (opts.onEvents) opts.onEvents(events, { from, to, head });
    return { done: to >= head - lag, events: events.length, from, to };
  }

  function plan(ms) { clearTimeout(timer); if (running) timer = setTimeout(loop, ms); }
  async function loop() {
    if (!running || busy) return;
    busy = true;
    try {
      const r = await step();
      fails = 0;
      if (opts.onState) opts.onState('live', { head, next });
      busy = false;
      plan(r.done ? interval : 1200);
    } catch (e) {
      busy = false; fails++; stats.errors++;
      const wait = Math.min(120000, interval * 2 ** Math.min(fails - 1, 4));
      if (opts.onState) opts.onState(fails >= 2 ? 'paused' : 'retry', { error: e.message, wait, fails });
      plan(wait);
    }
  }
  return {
    start() { if (running) return; running = true; if (opts.onState) opts.onState('starting', {}); loop(); },
    stop() { running = false; clearTimeout(timer); },
    retryNow() { if (running) { fails = 0; plan(0); } },
    get running() { return running; },
    step, stats, prices, pools,
  };
}
