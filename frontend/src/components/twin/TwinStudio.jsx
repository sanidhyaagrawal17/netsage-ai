// TwinStudio.jsx - Digital Twin Canvas Studio (React Flow canvas + palette + inspector + packet dock).
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ReactFlow, ReactFlowProvider, Background, Controls, MiniMap, useNodesState, useReactFlow,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { toast } from 'sonner';
import {
  Scissors, ShieldCheck, FileInput, Undo2, Redo2, Trash2, Download, Upload, Image as ImageIcon,
  Maximize2, Minimize2, X, LayoutGrid, Scan, ChevronDown, Loader2,
} from 'lucide-react';
import { useAppContext } from '../../context/AppContext';
import { twinNodeTypes, DEVICE_PALETTE, getUniqueDeviceIdentity } from './TwinNodes';
import { twinEdgeTypes } from './TwinEdges';
import TwinPacketTimeline, { deriveWalkOverlay, normId } from './TwinPacketTimeline';
import TwinInspector from './TwinInspector';

const PRESETS = [
  { v: 'trunk_pruned', label: 'Trunk VLAN Pruned' },
  { v: 'native_vlan_mismatch', label: 'Native VLAN Mismatch' },
  { v: 'ospf_area_mismatch', label: 'OSPF Area Mismatch' },
  { v: 'healthy', label: 'Healthy Campus' },
];
const tbtn = 'shrink-0 h-7 inline-flex items-center gap-1 px-2 rounded-md border border-slate-700/70 text-[11px] text-slate-300 hover:bg-white/5 disabled:opacity-40 disabled:cursor-not-allowed whitespace-nowrap';
const menuItem = 'block w-full text-left px-2 py-1.5 rounded text-[11px] text-slate-300 hover:bg-white/5 whitespace-nowrap';

const titleCase = (s) => String(s || '').replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());

// Dropdown that closes on outside pointerdown (capture phase so ReactFlow panes cannot swallow it) / Escape.
function Menu({ label, isOpen, onToggle, onClose, children, align = 'right' }) {
  const ref = useRef(null);
  useEffect(() => {
    if (!isOpen) return undefined;
    const onOutside = (e) => { if (ref.current && !ref.current.contains(e.target)) onClose(); };
    const onKey = (e) => { if (e.key === 'Escape') { e.stopPropagation(); onClose(); } };
    document.addEventListener('pointerdown', onOutside, true);
    window.addEventListener('keydown', onKey, true);
    return () => { document.removeEventListener('pointerdown', onOutside, true); window.removeEventListener('keydown', onKey, true); };
  }, [isOpen, onClose]);
  return (
    <div ref={ref} className="relative shrink-0">
      <button type="button" aria-haspopup="menu" aria-expanded={isOpen} onClick={onToggle} title={label} className={`${tbtn} px-1.5 @min-[640px]:px-2`}>{label} <ChevronDown className="w-3 h-3" aria-hidden="true" /></button>
      {isOpen && (
        <div role="menu" className={`absolute ${align === 'right' ? 'right-0' : 'left-0'} top-full mt-1 min-w-[170px] rounded-md border border-slate-700/80 bg-[#0b1019] p-1 shadow-xl z-50`}>
          {children(onClose)}
        </div>
      )}
    </div>
  );
}

async function api(url, body, method = 'POST') {
  const res = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof j.detail === 'string' ? j.detail : `Request failed (${res.status})`);
  return j;
}

function sourceBadge(t) {
  const src = String(t?.topology_source || 'baseline').toLowerCase();
  const scenario = String(t?.campus_scenario || '').toLowerCase();
  if (src === 'llm' || /llm|design|generated/.test(src) || scenario === 'llm_generated') return 'LLM Designed';
  if (t?.is_campus || src.includes('campus')) return scenario ? `Campus · ${titleCase(scenario)}` : 'Campus';
  if (src === 'baseline') return 'Baseline';
  return 'Custom';
}

function freeSpot(nodes, x, y) {
  let px = x, py = y, guard = 0;
  while (guard++ < 60 && nodes.some((n) => Math.abs(n.position.x - px) < 190 && Math.abs(n.position.y - py) < 110)) {
    px += 200;
    if (guard % 6 === 0) { px = x; py += 120; }
  }
  return { x: Math.round(px), y: Math.round(py) };
}

function toBuildPayload(rf) {
  const nodes = (rf.nodes || []).filter((n) => n.type !== 'buildingZone').map((n) => ({
    id: n.data?.rawId || n.id, type: n.data?.deviceType || 'Router', ip: (n.data?.ip || '').split('/')[0] || undefined,
    x: n.position?.x, y: n.position?.y,
  }));
  const links = (rf.edges || []).map((e) => ({
    source: e.data?.rawSource || e.source, target: e.data?.rawTarget || e.target, is_trunk: !!e.data?.is_trunk,
    native_vlan: e.data?.native_vlan, allowed_vlans: e.data?.allowed_vlans, label: e.data?.label,
  }));
  return { action: 'BUILD_TOPOLOGY', nodes, links, layout: 'hierarchical' };
}

function exportPng(nodes, edges, title) {
  const real = nodes.filter((n) => n.type !== 'buildingZone');
  if (!real.length) { toast.error('Nothing to export'); return; }
  const W = 1600, H = 900, pad = 60, nw = 160, nh = 46;
  const xs = real.map((n) => n.position.x), ys = real.map((n) => n.position.y);
  const minX = Math.min(...xs), minY = Math.min(...ys);
  const bw = Math.max(...xs) - minX + nw, bh = Math.max(...ys) - minY + nh;
  const s = Math.min((W - pad * 2) / bw, (H - pad * 2) / bh, 1.5);
  const ox = (W - bw * s) / 2 - minX * s, oy = (H - bh * s) / 2 - minY * s;
  const c = document.createElement('canvas'); c.width = W; c.height = H;
  const g = c.getContext('2d');
  g.fillStyle = '#07090e'; g.fillRect(0, 0, W, H);
  const pos = new Map(real.map((n) => [n.id, { x: n.position.x * s + ox, y: n.position.y * s + oy }]));
  edges.forEach((e) => {
    const a = pos.get(e.source), b = pos.get(e.target);
    if (!a || !b) return;
    const st = String(e.data?.status || 'up').toLowerCase();
    g.strokeStyle = st === 'down' ? '#fb7185' : st === 'mismatch' ? '#fbbf24' : '#38bdf8';
    g.lineWidth = 2; g.setLineDash(st === 'down' ? [8, 6] : []);
    g.beginPath(); g.moveTo(a.x + (nw * s) / 2, a.y + (nh * s) / 2); g.lineTo(b.x + (nw * s) / 2, b.y + (nh * s) / 2); g.stroke();
  });
  g.setLineDash([]);
  real.forEach((n) => {
    const p = pos.get(n.id);
    g.fillStyle = '#0c1018'; g.strokeStyle = 'rgba(255,255,255,0.25)'; g.lineWidth = 1.5;
    g.beginPath(); g.roundRect(p.x, p.y, nw * s, nh * s, 8); g.fill(); g.stroke();
    g.fillStyle = '#e4e4e7'; g.font = `${Math.max(11, 13 * s)}px monospace`; g.textBaseline = 'middle';
    g.fillText(String(n.data?.label || n.id).slice(0, 18), p.x + 10 * s, p.y + (nh * s) / 2);
  });
  g.fillStyle = '#71717a'; g.font = '14px monospace'; g.fillText(title, 20, 24);
  const a = document.createElement('a'); a.href = c.toDataURL('image/png'); a.download = 'digital-twin.png'; a.click();
}

function Studio() {
  const { state, dispatch } = useAppContext();
  const { screenToFlowPosition, fitView } = useReactFlow();
  const [meta, setMeta] = useState(null);
  const [nodes, setNodes, onNodesChange] = useNodesState([]);
  const [edges, setEdges] = useState([]);
  const [walk, setWalk] = useState(null);
  const [cone, setCone] = useState(null);
  const [coneBusy, setConeBusy] = useState(false);
  const [playing, setPlaying] = useState(true);
  const [drawer, setDrawer] = useState(null);
  const [openMenu, setOpenMenu] = useState(null);
  const closeMenu = useCallback(() => setOpenMenu(null), []);
  const canvasWrapRef = useRef(null);
  const [selNodeId, setSelNodeId] = useState(null);
  const [selEdgeId, setSelEdgeId] = useState(null);
  const [focusNodeId, setFocusNodeId] = useState(null);
  const [cegisSeed, setCegisSeed] = useState(null);
  const [busyLabel, setBusyLabel] = useState('');
  const focusNodeRef = useRef(null);
  const fitTimer = useRef(null);
  const [loading, setLoading] = useState(false);
  const [hist, setHist] = useState({ past: [], future: [] });
  const nodesRef = useRef(nodes); nodesRef.current = nodes;
  const edgesRef = useRef(edges); edgesRef.current = edges;
  const fileRef = useRef(null);

  const applyTopology = useCallback((p, { fit = false } = {}) => {
    const rf = p?.react_flow || p?.topology?.react_flow;
    if (!rf) return;
    const src = p.react_flow ? p : p.topology;
    setMeta(src);
    setNodes((rf.nodes || []).map((n) => ({ ...n })));
    setEdges((rf.edges || []).map((e) => ({ ...e, type: 'cisco' })));
    if (fit) setTimeout(() => fitView({ padding: 0.24, duration: 220 }), 60);
  }, [setNodes, fitView]);

  const snapshot = () => ({ nodes: nodesRef.current.map((n) => ({ ...n, selected: undefined })), edges: edgesRef.current });
  const pushHistory = () => setHist((h) => ({ past: [...h.past.slice(-29), snapshot()], future: [] }));

  const refetch = useCallback(async () => {
    try { applyTopology(await api('/api/topology/current', null, 'GET'), { fit: true }); } catch (e) { toast.error(e.message); }
  }, [applyTopology]);

  useEffect(() => { refetch(); }, [refetch]);

  const mutate = useCallback(async (payload, { quiet = false, record = true } = {}) => {
    if (record) pushHistory();
    try {
      const j = await api('/api/topology/mutate', payload);
      if (j.status === 'error') throw new Error(j.message || 'Mutation failed');
      if (payload.action !== 'MOVE_NODE') applyTopology(j);
      const mr = j.mutation_result;
      if (mr?.status === 'error') toast.error(mr.message || 'Mutation rejected');
      else if (!quiet && payload.action !== 'MOVE_NODE') toast.success(mr?.message || `${payload.action} applied`);
      return j;
    } catch (e) { toast.error(e.message); return null; }
  }, [applyTopology]);

  const restore = useCallback(async (rf) => {
    try {
      let j;
      const b = toBuildPayload(rf);
      try { j = await api('/api/topology/snapshot/import', { nodes: b.nodes, links: b.links, layout: 'hierarchical' }); if (!j.react_flow) throw new Error('no snapshot endpoint'); }
      catch { j = await api('/api/topology/mutate', b); }
      applyTopology(j);
    } catch (e) { toast.error(e.message); }
  }, [applyTopology]);

  const undo = async () => {
    const prev = hist.past[hist.past.length - 1];
    if (!prev) return;
    setHist((h) => ({ past: h.past.slice(0, -1), future: [snapshot(), ...h.future] }));
    await restore(prev);
  };
  const redo = async () => {
    const nxt = hist.future[0];
    if (!nxt) return;
    setHist((h) => ({ past: [...h.past, snapshot()], future: h.future.slice(1) }));
    await restore(nxt);
  };

  // ---- shell events
  useEffect(() => {
    const onTopo = (e) => {
      const d = e.detail;
      if (d?.topology?.react_flow || d?.react_flow) { applyTopology(d, { fit: true }); setWalk(null); setCone(null); }
      else refetch();
    };
    const onWalk = (e) => { setWalk(e.detail || null); setPlaying(true); };
    const onCone = (e) => { setCone(e.detail || null); setDrawer('cone'); };
    const onBusy = (e) => setBusyLabel(e.detail?.busy ? (e.detail.label || 'working') : '');
    window.addEventListener('netsage:topology-updated', onTopo);
    window.addEventListener('netsage:packet-walk', onWalk);
    window.addEventListener('netsage:fault-cone', onCone);
    window.addEventListener('netsage:twin-busy', onBusy);
    return () => {
      window.removeEventListener('netsage:topology-updated', onTopo);
      window.removeEventListener('netsage:packet-walk', onWalk);
      window.removeEventListener('netsage:fault-cone', onCone);
      window.removeEventListener('netsage:twin-busy', onBusy);
    };
  }, [applyTopology, refetch]);

  useEffect(() => {
    const onKey = (e) => {
      if (e.key !== 'Escape') return;
      if (drawer) setDrawer(null); else dispatch({ type: 'CLOSE_TOPOLOGY_MODAL' });
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [drawer, dispatch]);

  // ---- derived selection (always from live arrays)
  const selNode = useMemo(() => nodes.find((n) => n.id === selNodeId) || null, [nodes, selNodeId]);
  const selEdge = useMemo(() => edges.find((e) => e.id === selEdgeId) || null, [edges, selEdgeId]);
  useEffect(() => {
    if (selNodeId && !selNode) setSelNodeId(null);
    if (selEdgeId && !selEdge) setSelEdgeId(null);
  }, [selNode, selEdge, selNodeId, selEdgeId]);

  useEffect(() => {
    const node = selNode ? { id: selNode.data?.rawId || selNode.id, label: selNode.data?.label, type: selNode.data?.deviceType, ip: selNode.data?.ip, building: selNode.data?.building } : null;
    const edge = selEdge ? { id: selEdge.id, source: selEdge.data?.rawSource || selEdge.source, target: selEdge.data?.rawTarget || selEdge.target, isTrunk: !!selEdge.data?.is_trunk, status: selEdge.data?.status || 'up' } : null;
    dispatch({ type: 'SET_TWIN_SELECTION', payload: { node, edge } });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selNodeId, selEdgeId, !!selNode, !!selEdge]);

  const coneIds = useMemo(() => (cone?.cone_device_ids ?? cone?.cone_devices ?? []).map(normId), [cone]);
  const overlay = useMemo(() => deriveWalkOverlay(walk, nodes, edges), [walk, nodes, edges]);

  const displayNodes = useMemo(() => nodes.map((n) => {
    if (n.type === 'buildingZone') return n;
    const inCone = coneIds.includes(n.id);
    return {
      ...n, selected: n.id === selNodeId,
      data: { ...n.data, inCone, coneDimmed: coneIds.length > 0 && !inCone, focusHop: n.id === focusNodeId, dropHere: n.id === overlay.dropNodeId },
    };
  }), [nodes, coneIds, selNodeId, focusNodeId, overlay.dropNodeId]);

  const displayEdges = useMemo(() => edges.map((e) => {
    const both = coneIds.includes(e.source) && coneIds.includes(e.target);
    const walkHighlight = e.id === overlay.droppedEdgeKey ? 'dropped' : overlay.activeEdgeKeys.includes(e.id) ? 'delivered' : undefined;
    return {
      ...e, selected: e.id === selEdgeId,
      data: { ...e.data, isTrunk: !!e.data?.is_trunk, inCone: both, coneDimmed: coneIds.length > 0 && !both, walkHighlight, walkPlaying: playing, walkReverse: !!overlay.edgeDirs[e.id] },
    };
  }), [edges, coneIds, overlay, playing, selEdgeId]);

  // ---- canvas interactions
  const onNodeClick = (_, n) => { setOpenMenu(null); if (n.type === 'buildingZone') return; setSelNodeId(n.id); setSelEdgeId(null); setDrawer('node'); };
  const onEdgeClick = (_, e) => { setOpenMenu(null); setSelEdgeId(e.id); setSelNodeId(null); setDrawer('edge'); };
  const onPaneClick = () => { setOpenMenu(null); setSelNodeId(null); setSelEdgeId(null); setFocusNodeId(null); if (drawer === 'node' || drawer === 'edge') setDrawer(null); };
  const onConnect = (p) => {
    const a = nodesRef.current.find((n) => n.id === p.source), b = nodesRef.current.find((n) => n.id === p.target);
    if (!a || !b || a.id === b.id) return;
    mutate({ action: 'ADD_LINK', dev_a: a.data?.rawId || a.id, dev_b: b.data?.rawId || b.id });
  };
  const onNodeDragStop = (_, n) => mutate({ action: 'MOVE_NODE', id: n.data?.rawId || n.id, x: Math.round(n.position.x), y: Math.round(n.position.y) }, { quiet: true, record: true });

  const addDevice = (type, at) => {
    const { cfg, label } = getUniqueDeviceIdentity(type, nodesRef.current);
    const base = at || { x: 120, y: cfg.y };
    const p = freeSpot(nodesRef.current, base.x, base.y);
    mutate({ action: 'ADD_DEVICE', id: label, type: cfg.devType, ip: cfg.defaultIp || undefined, x: p.x, y: p.y });
  };
  const onDrop = (e) => {
    e.preventDefault();
    const t = e.dataTransfer.getData('application/reactflow');
    if (t) addDevice(t, screenToFlowPosition({ x: e.clientX, y: e.clientY }));
  };

  // ---- toolbar actions
  const loadPreset = async (v) => {
    setLoading(true); pushHistory();
    try { applyTopology(await api('/api/topology/campus/load', { scenario: v }), { fit: true }); setWalk(null); setCone(null); }
    catch (e) { toast.error(e.message); } finally { setLoading(false); }
  };
  const loadBaseline = async () => {
    pushHistory();
    const j = await mutate({ action: 'RESET' }, { record: false });
    if (j) { setWalk(null); setCone(null); setTimeout(() => fitView({ padding: 0.24 }), 60); }
  };
  const clearAll = async () => {
    pushHistory();
    try { applyTopology(await api('/api/topology/clear', {})); }
    catch { await mutate(toBuildPayload({ nodes: [], edges: [] }), { record: false }); }
    setWalk(null); setCone(null); setDrawer(null);
  };
  const autoLayout = async () => { await mutate({ action: 'AUTO_LAYOUT' }); setTimeout(() => fitView({ padding: 0.24, duration: 220 }), 80); };
  const slice = async () => {
    setConeBusy(true);
    try { setCone(await api('/api/topology/campus/slice', walk?.src && walk?.dst ? { src_host: walk.src, dst_host: walk.dst } : {})); }
    catch (e) { toast.error(e.message); } finally { setConeBusy(false); }
  };
  const exportJson = () => {
    const blob = new Blob([JSON.stringify({ react_flow: { nodes, edges }, meta: { source: meta?.topology_source, scenario: meta?.campus_scenario } }, null, 2)], { type: 'application/json' });
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = 'digital-twin.json'; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  const importJson = async (e) => {
    const f = e.target.files?.[0]; e.target.value = '';
    if (!f) return;
    try {
      const j = JSON.parse(await f.text());
      const rf = j.react_flow || j;
      if (!Array.isArray(rf.nodes)) throw new Error('Not a twin JSON export');
      pushHistory(); await restore(rf); toast.success('Imported topology');
    } catch (err) { toast.error(err.message); }
  };
  const askCopilot = (text) => dispatch({ type: 'FOCUS_COPILOT', payload: { text } });
  const focusHopNode = (id) => {
    setFocusNodeId(id); focusNodeRef.current = id; setSelNodeId(id); setSelEdgeId(null); setDrawer('node');
    fitView({ nodes: [{ id }], duration: 300, maxZoom: 1.1, padding: 0.8 });
  };
  const loadFix = (c) => {
    const commands = c?.remediation_commands ?? c?.recommended_fix_steps ?? [];
    setCegisSeed({ commands, target: c?.target_device || undefined, t: Date.now() });
    setDrawer('cegis');
  };
  const discussCone = (c) => {
    const ids = (c?.cone_device_ids ?? c?.cone_devices ?? []).join(', ');
    askCopilot(`Explain this fault cone (${ids}) and propose a verified fix.`);
  };

  const healthy = meta ? !meta.has_mismatch && (meta.reachability_l2 ?? true) !== false : true;
  const toggle = (d) => setDrawer((cur) => (cur === d ? null : d));

  // ---- smooth fitView so the rightmost column is never clipped (initial load, topology change, inspector / fullscreen resize)
  useEffect(() => { focusNodeRef.current = focusNodeId; }, [focusNodeId]);
  const scheduleFit = useCallback((mode = 'all') => {
    clearTimeout(fitTimer.current);
    fitTimer.current = setTimeout(() => requestAnimationFrame(() => {
      const fid = focusNodeRef.current;
      if (mode === 'resize' && fid) fitView({ nodes: [{ id: fid }], duration: 220, maxZoom: 1.1, padding: 0.8 });
      else fitView({ padding: 0.24, duration: 220 });
    }), 80);
  }, [fitView]);
  useEffect(() => () => clearTimeout(fitTimer.current), []);
  useEffect(() => {
    const el = canvasWrapRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    let timer = null;
    let lastW = el.clientWidth;
    let lastH = el.clientHeight;
    const ro = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect;
      if (!rect) return;
      const w = Math.round(rect.width);
      const h = Math.round(rect.height);
      if (w === lastW && h === lastH) return;
      if (w === 0 || h === 0) return;
      lastW = w;
      lastH = h;
      clearTimeout(timer);
      timer = setTimeout(() => {
        requestAnimationFrame(() => {
          const fid = focusNodeRef.current;
          if (fid) fitView({ nodes: [{ id: fid }], duration: 220, maxZoom: 1.1, padding: 0.8 });
          else fitView({ padding: 0.24, duration: 220 });
        });
      }, 120);
    });
    ro.observe(el);
    return () => { clearTimeout(timer); ro.disconnect(); };
  }, [fitView]);
  const topoKey = useMemo(() => nodes.map((n) => n.id).join('|'), [nodes]);
  useEffect(() => { if (topoKey) scheduleFit('all'); }, [topoKey, scheduleFit]);
  const inspectorMode = drawer;
  useEffect(() => { scheduleFit('resize'); }, [inspectorMode === null, state.isStudioFullscreen, scheduleFit]);
  // eslint-disable-next-line react-hooks/exhaustive-deps

  return (
    <div className="flex flex-col h-full w-full bg-[#090d14] text-slate-100 overflow-hidden" onDragOver={(e) => { e.preventDefault(); e.dataTransfer.dropEffect = 'move'; }} onDrop={onDrop}>
      {/* Zone 1 - single-row header */}
      <header className="@container flex-none h-11 px-2.5 border-b border-slate-800/80 bg-[#0b1019] flex items-center justify-between gap-1.5 whitespace-nowrap overflow-hidden">
        <div className="flex items-center gap-1.5 min-w-0 flex-1 overflow-hidden" title={sourceBadge(meta)}>
          <h2 className="truncate text-xs font-semibold text-white">{state.topologyTitle || meta?.topology_title || meta?.campus_meta?.title || 'Digital Twin Studio'}</h2>
          <span className="hidden @min-[660px]:inline-flex shrink-0 px-1.5 py-0.5 rounded border border-slate-700/70 text-[10px] font-mono text-slate-400">{sourceBadge(meta)}</span>
          <span
            title={healthy ? 'Healthy' : (meta?.fault_label || 'Fault Detected')}
            aria-label={healthy ? 'Healthy' : 'Fault Detected'}
            className={`shrink-0 inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full border text-[10px] font-mono ${healthy ? 'text-emerald-300 border-emerald-500/40 bg-emerald-500/10' : 'text-rose-300 border-rose-500/40 bg-rose-500/10'}`}
          >
            <span className={`w-1.5 h-1.5 rounded-full ${healthy ? 'bg-emerald-400' : 'bg-rose-400'}`} aria-hidden="true" />
            <span className="hidden @min-[600px]:inline">{healthy ? 'Healthy' : 'Fault Detected'}</span>
          </span>
          {busyLabel && <span role="status" className="shrink-0 hidden @min-[900px]:inline px-1.5 py-0.5 rounded-full border border-sky-500/40 bg-sky-500/10 text-[10px] font-mono text-sky-200 animate-pulse">Copilot: {busyLabel}</span>}
          {loading && <Loader2 className="shrink-0 w-3.5 h-3.5 animate-spin text-slate-400" aria-hidden="true" />}
        </div>
        <div className="flex items-center gap-1 shrink-0">
          <button type="button" onClick={() => toggle('cone')} title="Fault Cone" aria-label="Fault Cone" className={`${tbtn} px-1.5 @min-[640px]:px-2`}><Scissors className="w-3 h-3" aria-hidden="true" /><span className="hidden @min-[640px]:inline">Fault Cone</span></button>
          <button type="button" onClick={() => toggle('cegis')} title="CEGIS Verify" aria-label="CEGIS Verify" className={`${tbtn} px-1.5 @min-[640px]:px-2`}><ShieldCheck className="w-3 h-3" aria-hidden="true" /><span className="hidden @min-[640px]:inline">CEGIS</span></button>
          <button type="button" onClick={undo} disabled={!hist.past.length} title="Undo" aria-label="Undo" className={`${tbtn} px-1.5`}><Undo2 className="w-3 h-3" aria-hidden="true" /></button>
          <button type="button" onClick={redo} disabled={!hist.future.length} title="Redo" aria-label="Redo" className={`${tbtn} px-1.5`}><Redo2 className="w-3 h-3" aria-hidden="true" /></button>
          <Menu label="Presets" isOpen={openMenu === 'presets'} onToggle={() => setOpenMenu((m) => (m === 'presets' ? null : 'presets'))} onClose={closeMenu}>
            {(close) => (
              <>
                {PRESETS.map((p) => <button key={p.v} type="button" role="menuitem" onClick={() => { close(); loadPreset(p.v); }} className={menuItem}>Campus · {p.label}</button>)}
                <button type="button" role="menuitem" onClick={() => { close(); loadBaseline(); }} className={menuItem}>Baseline</button>
              </>
            )}
          </Menu>
          <Menu label="More" isOpen={openMenu === 'more'} onToggle={() => setOpenMenu((m) => (m === 'more' ? null : 'more'))} onClose={closeMenu}>
            {(close) => (
              <>
                <button type="button" role="menuitem" onClick={() => { close(); setDrawer('cli'); }} className={menuItem}>Import CLI</button>
                <button type="button" role="menuitem" onClick={() => { close(); exportJson(); }} className={menuItem}>Export JSON</button>
                <button type="button" role="menuitem" onClick={() => { close(); fileRef.current?.click(); }} className={menuItem}>Import JSON</button>
                <button type="button" role="menuitem" onClick={() => { close(); exportPng(nodes, edges, state.topologyTitle || 'Digital Twin Studio'); }} className={menuItem}>Export PNG</button>
                <button type="button" role="menuitem" onClick={() => { close(); clearAll(); }} className={`${menuItem} text-rose-300`}>Clear Canvas</button>
              </>
            )}
          </Menu>
          <input ref={fileRef} type="file" accept="application/json,.json" className="hidden" onChange={importJson} aria-label="Import topology JSON" />
          <button type="button" onClick={() => dispatch({ type: 'TOGGLE_STUDIO_FULLSCREEN' })} title={state.isStudioFullscreen ? 'Split view' : 'Fullscreen'} className={`${tbtn} px-1.5 @min-[820px]:px-2`}>
            {state.isStudioFullscreen ? <Minimize2 className="w-3 h-3" aria-hidden="true" /> : <Maximize2 className="w-3 h-3" aria-hidden="true" />}
            <span className="hidden @min-[820px]:inline">{state.isStudioFullscreen ? 'Split' : 'Fullscreen'}</span>
          </button>
          <button type="button" onClick={() => dispatch({ type: 'CLOSE_TOPOLOGY_MODAL' })} title="Close" aria-label="Close studio" className={`${tbtn} px-1.5`}><X className="w-3 h-3" aria-hidden="true" /></button>
        </div>
      </header>

      {/* Zone 2 - docked device palette strip */}
      <div className="@container flex-none h-10 px-2.5 border-b border-slate-800/60 bg-[#0d131f]/90 flex items-center justify-between gap-2 overflow-hidden">
        <div className="flex items-center gap-1 overflow-x-auto min-w-0 flex-1 scrollbar-none">
          {DEVICE_PALETTE.map(({ type, label, Icon }) => (
            <button key={type} type="button" draggable onDragStart={(e) => { e.dataTransfer.setData('application/reactflow', type); e.dataTransfer.effectAllowed = 'move'; }}
              onClick={() => addDevice(type)} title={`Add ${label} (click or drag)`} className={`${tbtn} px-1.5 @min-[640px]:px-2 cursor-grab`}>
              <Icon className="w-3 h-3" aria-hidden="true" />
              <span className="hidden @min-[640px]:inline">{label}</span>
            </button>
          ))}
        </div>
        <div className="flex items-center gap-1 shrink-0">
          <button type="button" onClick={autoLayout} title="Auto-Layout" className={`${tbtn} px-1.5 @min-[640px]:px-2`}>
            <LayoutGrid className="w-3 h-3" aria-hidden="true" />
            <span className="hidden @min-[520px]:inline">Auto-Layout</span>
          </button>
          <button type="button" onClick={() => fitView({ padding: 0.24, duration: 220 })} title="Fit View" className={`${tbtn} px-1.5 @min-[640px]:px-2`}>
            <Scan className="w-3 h-3" aria-hidden="true" />
            <span className="hidden @min-[520px]:inline">Fit View</span>
          </button>
        </div>
      </div>

      {/* Zone 3 - canvas + docked inspector */}
      <div className="flex-1 min-h-0 flex overflow-hidden relative">
        <div ref={canvasWrapRef} className="flex-1 min-w-0 h-full relative">
          <ReactFlow
            nodes={displayNodes} edges={displayEdges}
            nodeTypes={twinNodeTypes} edgeTypes={twinEdgeTypes}
            onNodesChange={onNodesChange}
            onConnect={onConnect} onNodeDragStop={onNodeDragStop}
            onNodeClick={onNodeClick} onEdgeClick={onEdgeClick} onPaneClick={onPaneClick}
            connectionMode="loose" fitView fitViewOptions={{ padding: 0.24 }} minZoom={0.1} maxZoom={2}
            proOptions={{ hideAttribution: true }} colorMode="dark"
          >
            <Background color="#1c2230" gap={24} />
            <Controls position="bottom-left" showInteractive={false} />
            <MiniMap pannable zoomable position="bottom-right" style={{ width: 130, height: 84 }} className="!bg-[#0b1019] !border !border-slate-800/80" maskColor="rgba(7,9,14,0.7)" nodeColor="#38bdf8" />
          </ReactFlow>
        </div>
        {inspectorMode !== null && (
          <TwinInspector
            drawer={drawer} onClose={() => setDrawer(null)}
            node={selNode} edge={selEdge} nodes={nodes} mutate={mutate} onAskCopilot={askCopilot}
            cone={cone} coneBusy={coneBusy} onSlice={slice} onLoadFix={loadFix} onDiscuss={discussCone}
            cegisSeed={cegisSeed} onTopology={(j) => { pushHistory(); applyTopology(j); }} walk={walk}
            onDeselect={() => { setSelNodeId(null); setSelEdgeId(null); setDrawer(null); }}
          />
        )}
      </div>

      {/* Zone 4 - docked packet timeline */}
      <TwinPacketTimeline
        nodes={nodes} edges={edges} walk={walk} overlay={overlay} coneIds={coneIds}
        playing={playing} onTogglePlay={() => setPlaying((p) => !p)}
        onWalk={(w) => { setWalk(w); setPlaying(true); }} onFocusNode={focusHopNode} focusNodeId={focusNodeId}
      />
    </div>
  );
}

export default function TwinStudio() {
  return (
    <ReactFlowProvider>
      <Studio />
    </ReactFlowProvider>
  );
}
