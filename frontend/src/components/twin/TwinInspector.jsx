// TwinInspector.jsx - mutually exclusive right drawer: node | edge | cone | cegis | cli.
import React, { useEffect, useState } from 'react';
import { X, MessageSquare, Trash2, Scissors, ShieldCheck, ShieldAlert, FileCode, Loader2 } from 'lucide-react';

const inp = 'w-full bg-[#07090e] border border-white/10 rounded-md px-2 py-1.5 text-xs font-mono text-zinc-100 focus:outline-none focus:border-sky-400/60';
const lbl = 'block text-[10px] uppercase tracking-wider text-zinc-500 mb-1';
const btn = 'inline-flex items-center justify-center gap-1.5 px-2.5 py-1.5 rounded-md border text-xs font-medium disabled:opacity-40 disabled:cursor-not-allowed';
const btnNeutral = `${btn} border-white/10 text-zinc-200 hover:bg-white/5`;
const btnSky = `${btn} border-sky-500/40 bg-sky-500/10 text-sky-200 hover:bg-sky-500/20`;
const btnRose = `${btn} border-rose-500/40 bg-rose-500/10 text-rose-200 hover:bg-rose-500/20`;

const TITLES = { node: 'Device', edge: 'Link', cone: 'Fault Cone', cegis: 'CEGIS Verify', cli: 'Import CLI' };

const SAMPLE_CLI = `hostname DIST-1
!
interface GigabitEthernet0/1
 switchport mode trunk
!
Device ID        Local Intrfce  Holdtme  Capability  Platform   Port ID
ACC-1            Gig 0/1        150      S I         WS-C2960   Gig 0/24
CORE-R1          Gig 0/2        160      R           ISR4331    Gig 0/0/1`;

function Field({ id, label, children }) {
  return (<div><label htmlFor={id} className={lbl}>{label}</label>{children}</div>);
}

async function postJson(url, body) {
  const res = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof j.detail === 'string' ? j.detail : `Request failed (${res.status})`);
  return j;
}

const DEFAULT_MODELS = {
  ciscoRouter: 'Cisco 4331 ISR', ciscoSwitch: 'Catalyst 2960', ciscoHost: 'Workstation PC', ciscoServer: 'Enterprise Server',
  ciscoCloud: 'ISP / Internet', ciscoAP: 'Wireless AP', ciscoFirewall: 'Security Appliance',
};

const formFromNode = (d) => ({
  ip: d.ip || '', vlan: String(d.vlan || '').match(/\d+/)?.[0] || '', gw: d.gw || '', building: d.building || '',
  floor: d.floor || '', tier: d.tier || '', vendor: d.vendor || '', model: d.model || '',
});

// Keyed by node.id by the parent, so state is initialised synchronously on the first frame (no blank flash).
function NodePanel({ node, mutate, onAskCopilot, onDone }) {
  const d = node.data || {};
  const vlanNum = String(d.vlan || '').match(/\d+/)?.[0] || '';
  const [f, setF] = useState(() => formFromNode(d));
  // Re-sync only when the backend value for the SAME node changes (e.g. after Apply).
  useEffect(() => {
    setF((p) => ({ ...p, ...formFromNode(d) }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [d.ip, d.gw, d.building, d.floor, d.tier, d.vendor, d.model, vlanNum]);
  const defaultModel = DEFAULT_MODELS[node.type] || '';
  const hostLabel = d.label || node.id;
  const set = (k) => (e) => setF((p) => ({ ...p, [k]: e.target.value }));
  const raw = d.rawId || d.label || node.id;
  const down = String(d.status).toLowerCase() === 'down';
  const save = () => {
    const p = { action: 'UPDATE_DEVICE', id: raw, ip: f.ip.split('/')[0] || undefined, gw: f.gw || undefined, building: f.building || undefined, floor: f.floor || undefined, tier: f.tier || undefined, vendor: f.vendor || undefined, model: f.model || undefined };
    if (f.vlan && /^\d+$/.test(f.vlan)) p.vlan = Number(f.vlan);
    mutate(p);
  };
  const fields = [['ip', 'IP'], ['vlan', 'VLAN'], ['gw', 'Gateway'], ['building', 'Building'], ['floor', 'Floor'], ['tier', 'Tier'], ['vendor', 'Vendor'], ['model', 'Model']];
  return (
    <div className="space-y-3">
      <div className="text-sm font-semibold text-white font-mono">{d.label || node.id} <span className="text-zinc-500 text-[11px]">{d.deviceType}</span></div>
      <button type="button" onClick={() => onAskCopilot(`Why is ${node.id} (${d.deviceType || 'device'}) misbehaving? Check its config and path.`)} className={`${btnSky} w-full`}>
        <MessageSquare className="w-3.5 h-3.5" aria-hidden="true" /> Ask Copilot about {hostLabel}
      </button>
      <div className="grid grid-cols-2 gap-2">
        {fields.map(([k, t]) => (
          <Field key={k} id={`twin-node-${k}`} label={t}><input id={`twin-node-${k}`} className={inp} value={f[k] ?? ''} onChange={set(k)} placeholder={k === 'model' ? defaultModel : undefined} /></Field>
        ))}
      </div>
      <div className="flex flex-wrap gap-2">
        <button type="button" onClick={save} className={btnNeutral}>Apply</button>
        <button type="button" onClick={() => mutate({ action: 'UPDATE_DEVICE', id: raw, status: down ? 'up' : 'down' })} className={down ? btnNeutral : btnRose}>
          {down ? 'Admin Up' : 'Admin Down'}
        </button>
        <button type="button" onClick={async () => { await mutate({ action: 'REMOVE_DEVICE', id: raw }); onDone(); }} className={btnRose}>
          <Trash2 className="w-3.5 h-3.5" aria-hidden="true" /> Delete
        </button>
      </div>
    </div>
  );
}

function EdgePanel({ edge, mutate, onAskCopilot, onDone }) {
  const d = edge.data || {};
  const [f, setF] = useState({ trunk: false, native: '1', allowed: '', label: '' });
  useEffect(() => {
    setF({ trunk: !!(d.is_trunk ?? d.isTrunk), native: String(d.native_vlan ?? 1), allowed: (d.allowed_vlans || []).join(','), label: d.label && !/^(802\.1Q|NATIVE|LINK)/.test(d.label) ? d.label : '' });
  }, [edge.id, d.is_trunk, d.isTrunk, d.native_vlan, d.allowed_vlans, d.label]);
  const a = d.rawSource || edge.source;
  const b = d.rawTarget || edge.target;
  const down = String(d.status || 'up').toLowerCase() === 'down';
  const save = () => {
    const allowed = f.allowed.split(',').map((x) => parseInt(x.trim(), 10)).filter((x) => Number.isInteger(x) && x > 0 && x < 4095);
    mutate({ action: 'UPDATE_LINK', dev_a: a, dev_b: b, is_trunk: f.trunk, native_vlan: parseInt(f.native, 10) || 1, allowed_vlans: f.trunk && allowed.length ? allowed : undefined, label: f.label || undefined });
  };
  return (
    <div className="space-y-3">
      <div className="text-sm font-semibold text-white font-mono">{a} ↔ {b}</div>
      <button type="button" onClick={() => onAskCopilot(`Analyze the link ${a} <-> ${b}: trunk/VLAN config and whether it breaks reachability.`)} className={`${btnSky} w-full`}>
        <MessageSquare className="w-3.5 h-3.5" aria-hidden="true" /> Ask Copilot about this link
      </button>
      <div className="flex gap-2" role="group" aria-label="Link mode">
        <button type="button" aria-pressed={f.trunk} onClick={() => setF((p) => ({ ...p, trunk: true }))} className={f.trunk ? btnSky : btnNeutral}>Trunk</button>
        <button type="button" aria-pressed={!f.trunk} onClick={() => setF((p) => ({ ...p, trunk: false }))} className={!f.trunk ? btnSky : btnNeutral}>Access</button>
      </div>
      <Field id="twin-edge-native" label="Native VLAN"><input id="twin-edge-native" className={inp} value={f.native} onChange={(e) => setF((p) => ({ ...p, native: e.target.value }))} /></Field>
      <Field id="twin-edge-allowed" label="Allowed VLANs (comma separated)"><input id="twin-edge-allowed" className={inp} placeholder="10,20,99" value={f.allowed} onChange={(e) => setF((p) => ({ ...p, allowed: e.target.value }))} /></Field>
      <Field id="twin-edge-label" label="Label"><input id="twin-edge-label" className={inp} value={f.label} onChange={(e) => setF((p) => ({ ...p, label: e.target.value }))} /></Field>
      <div className="flex flex-wrap gap-2">
        <button type="button" onClick={save} className={btnNeutral}>Apply</button>
        <button type="button" onClick={() => mutate({ action: 'SET_LINK_STATUS', dev_a: a, dev_b: b, status: down ? 'up' : 'down' })} className={down ? btnNeutral : btnRose}>{down ? 'No Shut' : 'Shut'}</button>
        <button type="button" onClick={async () => { await mutate({ action: 'REMOVE_LINK', dev_a: a, dev_b: b }); onDone(); }} className={btnRose}>
          <Trash2 className="w-3.5 h-3.5" aria-hidden="true" /> Delete
        </button>
      </div>
    </div>
  );
}

function ConePanel({ cone, busy, onSlice, onLoadFix, onDiscuss, totalDevices }) {
  const ids = cone?.cone_device_ids ?? cone?.cone_devices ?? [];
  const findings = cone?.findings ?? cone?.cone_findings ?? [];
  const rag = cone?.rag_snippets ?? cone?.rag_references ?? [];
  const fix = cone?.remediation_commands ?? cone?.recommended_fix_steps ?? [];
  return (
    <div className="space-y-3">
      <button type="button" onClick={onSlice} disabled={busy} className={`${btnSky} w-full`}>
        {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" /> : <Scissors className="w-3.5 h-3.5" aria-hidden="true" />} Slice Fault Cone
      </button>
      {cone && (
        <>
          <div className="rounded-md border border-amber-500/30 bg-amber-500/5 px-2.5 py-2 text-[11px] font-mono text-amber-200">
            {cone.total_devices ?? totalDevices} → {ids.length} devices · {Math.round(cone.token_reduction_pct ?? 0)}% token cut · {Math.round(cone.elapsed_ms ?? 0)} ms · 0 MB VRAM
          </div>
          <div className="flex flex-wrap gap-1">{ids.map((i) => <span key={i} className="px-1.5 py-0.5 rounded border border-amber-500/30 text-[10px] font-mono text-amber-200">{i}</span>)}</div>
          {findings.length > 0 && (
            <ul className="space-y-1 text-xs text-zinc-300 list-disc pl-4">
              {findings.slice(0, 8).map((f, i) => <li key={i}>{typeof f === 'string' ? f : f.description || JSON.stringify(f)}</li>)}
            </ul>
          )}
          {rag.length > 0 && (
            <div className="space-y-1.5">
              <div className={lbl}>Offline Multi-Vendor RAG</div>
              {rag.slice(0, 3).map((r, i) => (
                <div key={i} className="rounded-md border border-white/10 bg-white/[0.03] p-2 text-[11px] text-zinc-300">
                  <div className="text-sky-300 font-mono mb-0.5">{r.title || r.source || r.vendor || `Snippet ${i + 1}`}</div>
                  {String(r.text || r.snippet || r.content || '').slice(0, 280)}
                </div>
              ))}
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            <button type="button" onClick={() => onLoadFix(cone)} disabled={fix.length === 0 && !ids.length} className={btnNeutral}><FileCode className="w-3.5 h-3.5" aria-hidden="true" /> Load Fix into CEGIS</button>
            <button type="button" onClick={() => onDiscuss(cone)} className={btnNeutral}><MessageSquare className="w-3.5 h-3.5" aria-hidden="true" /> Discuss Cone in Chat</button>
          </div>
        </>
      )}
    </div>
  );
}

function CegisPanel({ nodes, seed, onTopology, walk }) {
  const devices = nodes.filter((n) => n.type !== 'buildingZone');
  const [target, setTarget] = useState('');
  const [cmds, setCmds] = useState('');
  const [res, setRes] = useState(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  useEffect(() => {
    if (seed) { setCmds((seed.commands || []).join('\n')); if (seed.target) setTarget(seed.target); setRes(null); }
  }, [seed]);
  const run = async (commit) => {
    const steps = cmds.split('\n').map((s) => s.trim()).filter(Boolean);
    if (!steps.length) { setErr('Enter at least one CLI command'); return; }
    setBusy(true); setErr('');
    try {
      const j = await postJson('/api/topology/pre-change-diff', {
        fix_steps: steps, commit, target_device: target || undefined,
        protocol: walk?.protocol || 'tcp', dst_port: walk?.dst_port ?? 80,
      });
      setRes(j.impact_diff || null);
      if (commit && j.committed) onTopology(j);
    } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  const flows = res ? [...(res.restored_flows || []), ...(res.regressed_flows || []), ...(res.still_broken_flows || [])] : [];
  return (
    <div className="space-y-3">
      <Field id="twin-cegis-target" label="Target device">
        <select id="twin-cegis-target" className={inp} value={target} onChange={(e) => setTarget(e.target.value)}>
          <option value="">Auto-detect</option>
          {devices.map((n) => <option key={n.id} value={n.data?.rawId || n.id}>{n.data?.label || n.id}</option>)}
        </select>
      </Field>
      <Field id="twin-cegis-cmds" label="CLI commands (one per line)">
        <textarea id="twin-cegis-cmds" rows={5} className={inp} placeholder={'interface Gi0/3\nswitchport trunk allowed vlan add 20'} value={cmds} onChange={(e) => setCmds(e.target.value)} />
      </Field>
      <div className="flex gap-2">
        <button type="button" onClick={() => run(false)} disabled={busy} className={btnSky}>{busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" /> : null} Verify (ΔR)</button>
        <button type="button" onClick={() => run(true)} disabled={busy || !res?.safe_to_commit} className={`${btn} border-emerald-500/40 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20`}>Commit Verified Fix</button>
      </div>
      {err && <div role="alert" className="text-xs text-rose-300">{err}</div>}
      {res && (
        <>
          <div className="flex flex-wrap gap-1.5 text-[10px] font-mono">
            <span className={`px-1.5 py-0.5 rounded border ${res.zero_collateral_regression ? 'text-emerald-300 border-emerald-500/40' : 'text-rose-300 border-rose-500/40'}`}>
              {res.zero_collateral_regression ? <ShieldCheck className="inline w-3 h-3 mr-1" aria-hidden="true" /> : <ShieldAlert className="inline w-3 h-3 mr-1" aria-hidden="true" />}Zero Collateral Regression: {res.zero_collateral_regression ? 'PASS' : 'FAIL'}
            </span>
            <span className={`px-1.5 py-0.5 rounded border ${res.guard_verified ? 'text-emerald-300 border-emerald-500/40' : 'text-rose-300 border-rose-500/40'}`}>Guard: {res.guard_verified ? 'VERIFIED' : 'BLOCKED'}</span>
          </div>
          {(res.guard_violations || []).map((v, i) => <div key={i} className="text-[11px] text-rose-300">{v}</div>)}
          <div className="text-xs font-mono text-zinc-200">Reachability {res.pre_reachability_pct}% → {res.post_reachability_pct}% <span className="text-zinc-500">(Δ {res.delta_pct})</span></div>
          <div tabIndex={0} role="region" aria-labelledby="cegis-flows-caption" className="max-h-48 overflow-auto rounded-md border border-white/10">
            <table className="w-full text-[11px] font-mono text-left">
              <caption id="cegis-flows-caption" className="sr-only">Flow changes after staged fix</caption>
              <thead className="sticky top-0 bg-[#0c1018] text-zinc-500">
                <tr><th scope="col" className="px-2 py-1">Flow</th><th scope="col" className="px-2 py-1">Before</th><th scope="col" className="px-2 py-1">After</th></tr>
              </thead>
              <tbody>
                {flows.map((f) => (
                  <tr key={f.flow_id} className="border-t border-white/5 text-zinc-300">
                    <td className="px-2 py-1">{f.src}→{f.dst}</td>
                    <td className="px-2 py-1">{f.pre_status}</td>
                    <td className={`px-2 py-1 ${f.post_status === 'DELIVERED' ? 'text-emerald-300' : 'text-rose-300'}`}>{f.post_status}</td>
                  </tr>
                ))}
                {flows.length === 0 && <tr><td colSpan={3} className="px-2 py-2 text-zinc-500">No flow changes.</td></tr>}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}

function CliPanel({ onTopology }) {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  const run = async () => {
    setBusy(true); setMsg('');
    try {
      const j = await postJson('/api/topology/import-cli', { cli_text: text });
      if (j.status === 'error') setMsg(j.message || 'No devices detected'); else { onTopology(j); setMsg('Imported'); }
    } catch (e) { setMsg(e.message); } finally { setBusy(false); }
  };
  return (
    <div className="space-y-3">
      <Field id="twin-cli-text" label="show cdp neighbors / show running-config">
        <textarea id="twin-cli-text" rows={12} className={inp} value={text} onChange={(e) => setText(e.target.value)} />
      </Field>
      <div className="flex gap-2">
        <button type="button" onClick={() => setText(SAMPLE_CLI)} className={btnNeutral}>Sample snippet</button>
        <button type="button" onClick={run} disabled={busy || !text.trim()} className={btnSky}>{busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" /> : null} Import</button>
      </div>
      {msg && <div role="status" className="text-xs text-zinc-300">{msg}</div>}
    </div>
  );
}

export default function TwinInspector({ drawer, onClose, node, edge, nodes, mutate, onAskCopilot, cone, coneBusy, onSlice, onLoadFix, onDiscuss, cegisSeed, onTopology, walk, onDeselect }) {
  if (!drawer) return null;
  return (
    <aside aria-label={`${TITLES[drawer]} inspector`} className="w-[290px] xl:w-[310px] shrink-0 h-full border-l border-slate-800/80 bg-[#0b1019] overflow-y-auto flex flex-col">
      <div className="sticky top-0 z-10 flex-none flex items-center justify-between px-3 py-2 border-b border-slate-800/60 bg-[#0b1019]">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-300">{TITLES[drawer]}</h3>
        <button type="button" onClick={onClose} aria-label="Close inspector" className="p-1 rounded text-zinc-400 hover:text-white hover:bg-white/5"><X className="w-4 h-4" aria-hidden="true" /></button>
      </div>
      <div className="flex-1 p-3">
      {drawer === 'node' && node && <NodePanel key={node.id} node={node} mutate={mutate} onAskCopilot={onAskCopilot} onDone={onDeselect} />}
      {drawer === 'edge' && edge && <EdgePanel key={edge.id} edge={edge} mutate={mutate} onAskCopilot={onAskCopilot} onDone={onDeselect} />}
      {drawer === 'cone' && <ConePanel cone={cone} busy={coneBusy} onSlice={onSlice} onLoadFix={onLoadFix} onDiscuss={onDiscuss} totalDevices={nodes.filter((n) => n.type !== 'buildingZone').length} />}
      {drawer === 'cegis' && <CegisPanel nodes={nodes} seed={cegisSeed} onTopology={onTopology} walk={walk} />}
      {drawer === 'cli' && <CliPanel onTopology={onTopology} />}
      </div>
    </aside>
  );
}
