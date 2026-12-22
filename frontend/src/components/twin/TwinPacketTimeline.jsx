// TwinPacketTimeline.jsx - compact packet-walk dock + overlay derivation helpers.
import React, { useEffect, useMemo, useState } from 'react';
import { Play, Pause, Route, Zap, Loader2, ChevronDown } from 'lucide-react';
import { toast } from 'sonner';

export const normId = (v) => String(v ?? '').toLowerCase().replace(/\s+/g, '-');
const rawOf = (n) => n?.data?.rawId || n?.data?.label || n?.id;

export const PROTOCOLS = [
  { v: 'icmp:0', label: 'ICMP', protocol: 'icmp', port: 0 },
  { v: 'tcp:80', label: 'TCP:80', protocol: 'tcp', port: 80 },
  { v: 'tcp:443', label: 'TCP:443', protocol: 'tcp', port: 443 },
  { v: 'tcp:22', label: 'SSH:22', protocol: 'tcp', port: 22 },
  { v: 'udp:53', label: 'DNS:53', protocol: 'udp', port: 53 },
];

const isEndpoint = (n) => /host|server|pc|endpoint/i.test(n?.data?.deviceType || '') || n?.type === 'ciscoHost' || n?.type === 'ciscoServer';

function layerShort(l) {
  const s = String(l || '').trim();
  if (/^L\d/i.test(s)) return s.slice(0, 2).toUpperCase();
  const k = s.toLowerCase();
  if (k.startsWith('phys')) return 'L1';
  if (k.startsWith('data') || k.startsWith('link') || k.startsWith('l2')) return 'L2';
  if (k.startsWith('net') || k.startsWith('local')) return 'L3';
  if (k.startsWith('trans')) return 'L4';
  if (k.startsWith('app')) return 'L7';
  return s || 'L?';
}

export function deriveWalkOverlay(walk, nodes = [], edges = []) {
  const empty = { activeEdgeKeys: [], droppedEdgeKey: null, edgeDirs: {}, hopNodes: [], dropNodeId: null, statusLabel: '', protocolLabel: '', hops: [] };
  if (!walk || typeof walk !== 'object') return empty;
  const delivered = walk.delivered ?? walk.reachable;
  const rawHops = Array.isArray(walk.hops) ? walk.hops : [];
  const nodeIds = new Set(nodes.map((n) => n.id));
  const byPair = new Map();
  edges.forEach((e) => {
    byPair.set(`${e.source}|${e.target}`, { e, rev: false });
    if (!byPair.has(`${e.target}|${e.source}`)) byPair.set(`${e.target}|${e.source}`, { e, rev: true });
  });
  const edgeIds = new Set(edges.map((e) => e.id));
  const activeEdgeKeys = [];
  const edgeDirs = {};
  let droppedEdgeKey = null;
  const hopNodes = [];
  const hops = rawHops.map((h, i) => {
    const fromId = normId(h.from);
    const toId = normId(h.to);
    let edgeId = h.edge_id && edgeIds.has(h.edge_id) ? h.edge_id : null;
    let rev = false;
    const pair = byPair.get(`${fromId}|${toId}`);
    if (pair && fromId !== toId) {
      if (!edgeId) edgeId = pair.e.id;
      rev = edgeId === pair.e.id ? pair.rev : false;
    }
    const dropped = String(h.status).toUpperCase() === 'DROP';
    if (edgeId && fromId !== toId) {
      if (dropped) droppedEdgeKey = edgeId;
      else if (!activeEdgeKeys.includes(edgeId)) activeEdgeKeys.push(edgeId);
      edgeDirs[edgeId] = rev;
    }
    [fromId, toId].forEach((id) => { if (nodeIds.has(id) && hopNodes[hopNodes.length - 1] !== id) hopNodes.push(id); });
    return { idx: h.hop ?? i + 1, from: h.from, to: h.to, fromId, toId, edgeId, dropped, layer: h.layer || '', detail: h.detail || '', status: dropped ? 'DROP' : 'PASS' };
  });
  let dropNodeId = null;
  if (!delivered) {
    dropNodeId = walk.dropped_at_node ? normId(walk.dropped_at_node) : null;
    if (!dropNodeId) {
      const d = hops.find((h) => h.dropped);
      dropNodeId = d ? (d.toId !== d.fromId && nodeIds.has(d.fromId) ? d.fromId : d.toId) : null;
    }
    if (!droppedEdgeKey && walk.dropped_at_edge && edgeIds.has(walk.dropped_at_edge)) droppedEdgeKey = walk.dropped_at_edge;
  }
  const proto = String(walk.protocol || '').toUpperCase();
  const protocolLabel = proto ? (walk.dst_port ? `${proto}:${walk.dst_port}` : proto) : '';
  const statusLabel = delivered
    ? `DELIVERED · ${hops.length} hops`
    : `DROP · ${layerShort(walk.drop_layer)}`;
  return { activeEdgeKeys, droppedEdgeKey, edgeDirs, hopNodes, dropNodeId, statusLabel, protocolLabel, hops };
}

export function autoPickPath(nodes = [], edges = [], coneIds = []) {
  const adj = new Map();
  nodes.forEach((n) => adj.set(n.id, []));
  edges.forEach((e) => { adj.get(e.source)?.push({ to: e.target, id: e.id }); adj.get(e.target)?.push({ to: e.source, id: e.id }); });
  const nodeMap = new Map(nodes.map((n) => [n.id, n]));
  const hosts = nodes.filter(isEndpoint);
  if (hosts.length < 2) return null;
  const bfs = (start, skipEdge) => {
    const dist = new Map([[start, 0]]);
    const q = [start];
    while (q.length) {
      const c = q.shift();
      (adj.get(c) || []).forEach(({ to, id }) => {
        if (id === skipEdge || dist.has(to)) return;
        dist.set(to, dist.get(c) + 1);
        q.push(to);
      });
    }
    return dist;
  };
  const nearestHost = (start, skipEdge, avoid) => {
    const d = bfs(start, skipEdge);
    let best = null;
    hosts.forEach((h) => { if (h.id !== avoid && d.has(h.id) && (!best || d.get(h.id) < best.d)) best = { id: h.id, d: d.get(h.id) }; });
    return best;
  };
  const cone = new Set((coneIds || []).map(normId));
  const bad = edges.filter((e) => {
    const s = String(e.data?.status || 'up').toLowerCase();
    return s === 'down' || s === 'mismatch';
  });
  const coneEdges = edges.filter((e) => cone.has(e.source) && cone.has(e.target));
  for (const e of [...bad, ...coneEdges]) {
    const a = nearestHost(e.source, e.id, null);
    const b = a && nearestHost(e.target, e.id, a.id);
    if (a && b && a.d + b.d + 1 <= 8) return { src: rawOf(nodeMap.get(a.id)), dst: rawOf(nodeMap.get(b.id)) };
  }
  const first = hosts[0];
  const d = bfs(first.id);
  let far = null;
  hosts.slice(1).forEach((h) => { const x = d.get(h.id); if (x && x <= 8 && (!far || x > far.d)) far = { id: h.id, d: x }; });
  const last = far ? nodeMap.get(far.id) : hosts[hosts.length - 1];
  return { src: rawOf(first), dst: rawOf(last) };
}

const sel = 'h-7 bg-[#0c1018] border border-slate-700/70 rounded-md text-[11px] font-mono text-slate-200 px-1.5 focus:outline-none focus:border-sky-400/60 max-w-[110px]';

export default function TwinPacketTimeline({ nodes, edges, walk, overlay, coneIds, playing, onTogglePlay, onWalk, onFocusNode, focusNodeId }) {
  const endpoints = useMemo(() => nodes.filter((n) => n.type !== 'buildingZone'), [nodes]);
  const [src, setSrc] = useState('');
  const [dst, setDst] = useState('');
  const [proto, setProto] = useState('tcp:80');
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState('');
  const [expanded, setExpanded] = useState(true);

  useEffect(() => {
    if (!walk) return;
    if (walk.src) setSrc(String(walk.src));
    if (walk.dst) setDst(String(walk.dst));
    const p = PROTOCOLS.find((x) => x.protocol === String(walk.protocol || '').toLowerCase() && x.port === Number(walk.dst_port ?? 0));
    if (p) setProto(p.v);
  }, [walk]);

  const trace = async (s, d) => {
    if (!s || !d) { setErr('Pick source and destination'); return; }
    const p = PROTOCOLS.find((x) => x.v === proto) || PROTOCOLS[1];
    setLoading(true); setErr('');
    try {
      const res = await fetch('/api/topology/packet-walk', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ src: s, dst: d, protocol: p.protocol, dst_port: p.port }),
      });
      const j = await res.json();
      if (!res.ok || j.detail) throw new Error(typeof j.detail === 'string' ? j.detail : 'Trace failed');
      onWalk(j);
    } catch (e) { setErr(e.message || 'Trace failed'); } finally { setLoading(false); }
  };

  const traceFault = () => {
    const pick = autoPickPath(nodes, edges, coneIds);
    if (!pick) { setErr('Need at least two endpoints'); return; }
    const faulted = (coneIds && coneIds.length > 0)
      || edges.some((e) => ['down', 'mismatch'].includes(String(e.data?.status || 'up').toLowerCase()))
      || nodes.some((n) => String(n.data?.status || 'up').toLowerCase() === 'down');
    if (!faulted) toast.info('Topology is healthy — running end-to-end baseline trace');
    setSrc(pick.src); setDst(pick.dst);
    trace(pick.src, pick.dst);
  };

  const delivered = walk && (walk.delivered ?? walk.reachable);
  const focusedHop = overlay.hops.find((h) => h.toId === focusNodeId || h.fromId === focusNodeId);
  const hasHops = overlay.hops.length > 0;
  const verdict = focusedHop
    ? { ok: !focusedHop.dropped, head: `${focusedHop.layer || 'Hop'} · ${focusedHop.status}`, text: focusedHop.detail }
    : (walk && !delivered && walk.drop_reason ? { ok: false, head: 'Dropped', text: walk.drop_reason } : null);
  const badge = walk && overlay.statusLabel
    ? `${overlay.statusLabel}${overlay.protocolLabel ? ` · ${overlay.protocolLabel}` : ''}`
    : 'Idle';

  return (
    <footer className="flex-none border-t border-slate-800/80 bg-[#0b1019] text-[11px]">
      <div className="px-3 py-1.5 flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-1.5 flex-wrap min-w-0">
          <button type="button" onClick={onTogglePlay} aria-label={playing ? 'Pause packet flow' : 'Play packet flow'} title={playing ? 'Pause packet flow' : 'Play packet flow'}
            className="h-7 w-7 inline-flex items-center justify-center rounded-md border border-slate-700/70 text-slate-300 hover:bg-white/5">
            {playing ? <Pause className="w-3.5 h-3.5" aria-hidden="true" /> : <Play className="w-3.5 h-3.5" aria-hidden="true" />}
          </button>
          <label htmlFor="twin-walk-src" className="sr-only">Source</label>
          <select id="twin-walk-src" value={src} onChange={(e) => setSrc(e.target.value)} className={sel}>
            <option value="">Src</option>
            {endpoints.map((n) => <option key={n.id} value={rawOf(n)}>{n.data?.label || n.id}</option>)}
          </select>
          <span className="text-slate-600" aria-hidden="true">→</span>
          <label htmlFor="twin-walk-dst" className="sr-only">Destination</label>
          <select id="twin-walk-dst" value={dst} onChange={(e) => setDst(e.target.value)} className={sel}>
            <option value="">Dst</option>
            {endpoints.map((n) => <option key={n.id} value={rawOf(n)}>{n.data?.label || n.id}</option>)}
          </select>
          <label htmlFor="twin-walk-proto" className="sr-only">Protocol</label>
          <select id="twin-walk-proto" value={proto} onChange={(e) => setProto(e.target.value)} className={sel}>
            {PROTOCOLS.map((p) => <option key={p.v} value={p.v}>{p.label}</option>)}
          </select>
          <button type="button" onClick={() => trace(src, dst)} disabled={loading}
            className="h-7 inline-flex items-center gap-1 px-2 rounded-md border border-sky-500/40 bg-sky-500/10 text-sky-200 hover:bg-sky-500/20 disabled:opacity-50">
            {loading ? <Loader2 className="w-3 h-3 animate-spin" aria-hidden="true" /> : <Route className="w-3 h-3" aria-hidden="true" />} Trace
          </button>
          <button type="button" onClick={traceFault} disabled={loading}
            className="h-7 inline-flex items-center gap-1 px-2 rounded-md border border-amber-500/40 bg-amber-500/10 text-amber-200 hover:bg-amber-500/20 disabled:opacity-50 whitespace-nowrap">
            <Zap className="w-3 h-3" aria-hidden="true" /> Trace Fault
          </button>
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          <span role="status" className={`px-2 py-0.5 rounded-full border font-mono font-semibold whitespace-nowrap ${!walk ? 'text-slate-400 border-slate-700/70' : delivered ? 'text-emerald-300 border-emerald-500/40 bg-emerald-500/10' : 'text-rose-300 border-rose-500/40 bg-rose-500/10'}`}>
            {badge}
          </span>
          {hasHops && (
            <button type="button" onClick={() => setExpanded((x) => !x)} aria-expanded={expanded} aria-label={expanded ? 'Collapse hop path' : 'Expand hop path'} title={expanded ? 'Collapse hop path' : 'Expand hop path'}
              className="h-7 w-7 inline-flex items-center justify-center rounded-md border border-slate-700/70 text-slate-300 hover:bg-white/5">
              <ChevronDown className={`w-3.5 h-3.5 transition-transform ${expanded ? '' : '-rotate-90'}`} aria-hidden="true" />
            </button>
          )}
        </div>
      </div>
      {err && <div role="alert" className="px-3 pb-1.5 text-rose-300">{err}</div>}
      {hasHops && expanded && (
        <>
          <div className="overflow-x-auto flex items-center gap-1 px-3 pb-1.5">
            {overlay.hopNodes.map((id, i) => {
              const n = nodes.find((x) => x.id === id);
              const isDrop = id === overlay.dropNodeId;
              return (
                <React.Fragment key={`${id}-${i}`}>
                  {i > 0 && <span className="shrink-0 text-slate-600" aria-hidden="true">→</span>}
                  <button type="button" onClick={() => onFocusNode(id)}
                    className={`shrink-0 whitespace-nowrap px-1.5 py-0.5 rounded border font-mono ${isDrop ? 'border-rose-500/60 text-rose-300 bg-rose-500/10' : id === focusNodeId ? 'border-sky-400/70 text-sky-200 bg-sky-500/10' : 'border-slate-700/70 text-slate-300 hover:bg-white/5'}`}>
                    {isDrop ? '✕ ' : ''}{n?.data?.label || id}
                  </button>
                </React.Fragment>
              );
            })}
          </div>
          {verdict && (
            <div className="px-3 pb-1.5 text-slate-400 truncate" title={verdict.text}>
              <span className={verdict.ok ? 'text-emerald-300' : 'text-rose-300'}>{verdict.head}</span> — {verdict.text}
            </div>
          )}
        </>
      )}
      {!hasHops && verdict && !verdict.ok && (
        <div className="px-3 pb-1.5 text-slate-400 truncate" title={verdict.text}>{verdict.text}</div>
      )}
    </footer>
  );
}
