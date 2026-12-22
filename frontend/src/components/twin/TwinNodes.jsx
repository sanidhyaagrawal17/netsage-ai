// TwinNodes.jsx - sleek dark Cisco device node cards for the Digital Twin Studio.
// Handles: left/top = target, right/bottom = source; TwinStudio sets connectionMode=loose.
import React from 'react';
import { Handle, Position } from '@xyflow/react';
import { Network, Server, Laptop, ShieldAlert, Cloud, Wifi } from 'lucide-react';

function NodeMetaTags({ data }) {
  const tags = [];
  if (data?.building) tags.push(data.building);
  if (data?.floor !== undefined && data?.floor !== null && data?.floor !== '') {
    const fl = String(data.floor);
    tags.push(fl.toLowerCase().startsWith('f') ? fl.toUpperCase() : `F${fl}`);
  }
  if (data?.vendor) tags.push(data.vendor);
  if (tags.length === 0) return null;
  return (
    <div className="flex flex-wrap items-center gap-1 mt-1.5">
      {tags.map((tag, i) => (
        <span
          key={i}
          className="text-[9px] font-mono px-1.5 py-0.5 rounded bg-white/[0.04] border border-white/10 text-zinc-400 leading-none"
        >
          {tag}
        </span>
      ))}
    </div>
  );
}

function getConeRingClass(data) {
  if (data?.dropHere) {
    return 'ring-2 ring-rose-500/90 shadow-[0_0_26px_rgba(244,63,94,0.5)] border-rose-500/80 animate-pulse';
  }
  if (data?.focusHop) {
    return 'ring-2 ring-sky-400/90 shadow-[0_0_24px_rgba(56,189,248,0.45)] border-sky-400/80';
  }
  if (data?.inCone) {
    return 'ring-2 ring-amber-400/80 shadow-[0_0_24px_rgba(251,191,36,0.35)] border-amber-400/70';
  }
  return '';
}

function getConeDimClass(data) {
  return data?.coneDimmed ? 'opacity-25 grayscale-[0.4]' : 'opacity-100';
}

function RouterDeviceGlyph({ className = 'w-11 h-11' }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 48 48" className={className} fill="none" xmlns="http://www.w3.org/2000/svg">
      <defs>
        <radialGradient id="rtr-body" cx="50%" cy="40%" r="55%">
          <stop offset="0%" stopColor="#1e293b" />
          <stop offset="100%" stopColor="#0a0f1d" />
        </radialGradient>
      </defs>
      <circle cx="24" cy="24" r="21" fill="url(#rtr-body)" stroke="#0284c7" strokeWidth="2" />
      <circle cx="24" cy="24" r="16" stroke="#38bdf8" strokeWidth="1" strokeDasharray="2 3" opacity="0.4" />
      <circle cx="24" cy="24" r="3.5" fill="#38bdf8" />
      <path d="M24 20.5V10M20.5 13.5L24 10L27.5 13.5" stroke="#38bdf8" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M27.5 24H38M34.5 20.5L38 24L34.5 27.5" stroke="#38bdf8" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M24 38V27.5M20.5 31L24 27.5L27.5 31" stroke="#38bdf8" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M10 24H20.5M13.5 20.5L10 24L13.5 27.5" stroke="#38bdf8" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx="16" cy="39" r="1.5" fill="#34d399" />
      <circle cx="24" cy="40.5" r="1.5" fill="#34d399" />
      <circle cx="32" cy="39" r="1.5" fill="#38bdf8" />
    </svg>
  );
}

function SwitchDeviceGlyph({ isMismatch = false, className = 'w-13 h-9' }) {
  const strokeColor = isMismatch ? '#f43f5e' : '#38bdf8';
  const ledColor = isMismatch ? '#f43f5e' : '#34d399';
  return (
    <svg aria-hidden="true" viewBox="0 0 56 36" className={className} fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="1" y="6" width="3" height="24" rx="1" fill="#334155" stroke="#475569" strokeWidth="0.5" />
      <rect x="52" y="6" width="3" height="24" rx="1" fill="#334155" stroke="#475569" strokeWidth="0.5" />
      <rect x="4" y="4" width="48" height="28" rx="3" fill="#090d16" stroke={strokeColor} strokeWidth="1.5" />
      <path d="M14 12H38M33 9L38 12L33 15" stroke={strokeColor} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M42 19H18M23 16L18 19L23 22" stroke={strokeColor} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      {[10, 15, 20, 25, 31, 36, 41, 46].map((x, i) => (
        <g key={i}>
          <rect x={x - 1.5} y="25" width="3.5" height="4" rx="0.5" fill="#0f172a" stroke="#334155" strokeWidth="0.5" />
          <circle cx={x} cy="23.5" r="0.8" fill={ledColor} />
        </g>
      ))}
    </svg>
  );
}

function HostDeviceGlyph({ className = 'w-11 h-10' }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 48 44" className={className} fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="6" y="4" width="36" height="25" rx="3" fill="#0a0f1d" stroke="#10b981" strokeWidth="1.5" />
      <rect x="9" y="7" width="30" height="19" rx="1.5" fill="#031f17" />
      <path d="M12 13L15 15.5L12 18" stroke="#34d399" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
      <line x1="17" y1="18" x2="21" y2="18" stroke="#34d399" strokeWidth="1.5" strokeLinecap="round" />
      <path d="M13 22H19L22 19L25 24L28 21H35" stroke="#10b981" strokeWidth="1" strokeLinecap="round" opacity="0.6" />
      <path d="M22 29V34H26V29" fill="#1e293b" stroke="#334155" strokeWidth="1" />
      <rect x="15" y="34" width="18" height="4" rx="1.5" fill="#1e293b" stroke="#10b981" strokeWidth="1" />
    </svg>
  );
}

function ServerDeviceGlyph({ className = 'w-12 h-9' }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 52 38" className={className} fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="3" y="4" width="46" height="30" rx="3" fill="#0a0f1d" stroke="#38bdf8" strokeWidth="1.5" />
      {[8, 16, 24].map((y, i) => (
        <g key={i}>
          <rect x="9" y={y} width="24" height="6" rx="1" fill="#0f172a" stroke="#1e293b" strokeWidth="0.8" />
          <line x1="12" y1={y + 3} x2="28" y2={y + 3} stroke="#334155" strokeWidth="0.8" />
          <circle cx="30" cy={y + 3} r="1" fill={i === 1 ? '#f59e0b' : '#34d399'} />
        </g>
      ))}
      <circle cx="43.5" cy="11" r="1.2" fill="#34d399" />
      <circle cx="43.5" cy="16" r="1.2" fill="#38bdf8" />
      <circle cx="43.5" cy="21" r="1.2" fill="#38bdf8" opacity="0.6" />
    </svg>
  );
}

function CloudDeviceGlyph({ className = 'w-12 h-9' }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 52 36" className={className} fill="none" xmlns="http://www.w3.org/2000/svg">
      <path
        d="M16 28H38C43 28 47 24 47 19.5C47 15.2 43.8 11.6 39.7 11.1C38.2 6.5 33.8 3 28.5 3C22.4 3 17.3 7.5 16.5 13.5C12.5 14.1 9 17.5 9 21.8C9 25.2 12.1 28 16 28Z"
        fill="#080d1a"
        stroke="#38bdf8"
        strokeWidth="1.8"
      />
      <path d="M28 9L21 19H29L24 27" stroke="#38bdf8" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function AccessPointDeviceGlyph({ className = 'w-11 h-10' }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 46 42" className={className} fill="none" xmlns="http://www.w3.org/2000/svg">
      <path d="M9 14C6.5 18 6.5 24 9 28" stroke="#f59e0b" strokeWidth="1.5" strokeLinecap="round" opacity="0.5" />
      <path d="M5 10C1.5 16 1.5 26 5 32" stroke="#f59e0b" strokeWidth="1.5" strokeLinecap="round" opacity="0.3" />
      <path d="M37 14C39.5 18 39.5 24 37 28" stroke="#f59e0b" strokeWidth="1.5" strokeLinecap="round" opacity="0.5" />
      <path d="M41 10C44.5 16 44.5 26 41 32" stroke="#f59e0b" strokeWidth="1.5" strokeLinecap="round" opacity="0.3" />
      <circle cx="23" cy="21" r="14" fill="#0a0f1d" stroke="#d97706" strokeWidth="1.8" />
      <circle cx="23" cy="21" r="8" stroke="#f59e0b" strokeWidth="1" strokeDasharray="2 2" opacity="0.6" />
      <circle cx="23" cy="21" r="3" fill="#f59e0b" />
    </svg>
  );
}

function FirewallDeviceGlyph({ className = 'w-12 h-9' }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 52 36" className={className} fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect x="3" y="4" width="46" height="28" rx="3" fill="#18080c" stroke="#f43f5e" strokeWidth="1.8" />
      <path d="M12 9H24V27H12Z" fill="#1c0a0e" stroke="#e11d48" strokeWidth="1" />
      <line x1="12" y1="15" x2="24" y2="15" stroke="#e11d48" strokeWidth="1" />
      <line x1="12" y1="21" x2="24" y2="21" stroke="#e11d48" strokeWidth="1" />
      <line x1="18" y1="9" x2="18" y2="15" stroke="#e11d48" strokeWidth="1" />
      <line x1="15" y1="15" x2="15" y2="21" stroke="#e11d48" strokeWidth="1" />
      <line x1="21" y1="15" x2="21" y2="21" stroke="#e11d48" strokeWidth="1" />
      <line x1="18" y1="21" x2="18" y2="27" stroke="#e11d48" strokeWidth="1" />
      <path d="M28 13H42M38 10L42 13L38 16" stroke="#f43f5e" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M42 22H28M32 19L28 22L32 25" stroke="#34d399" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function StatusDot({ data }) {
  const isDown = String(data?.status || 'up').toLowerCase() === 'down';
  const isMismatch = !!data?.isMismatch;
  if (isDown) {
    return <span className="w-2 h-2 rounded-full bg-rose-500 shadow-[0_0_8px_#f43f5e]" title="Admin Status: Down" />;
  }
  if (isMismatch) {
    return <span className="w-2 h-2 rounded-full bg-amber-400 shadow-[0_0_8px_#f59e0b] animate-ping" title="Mismatch / Fault" />;
  }
  return <span className="w-2 h-2 rounded-full bg-emerald-400 shadow-[0_0_8px_#34d399]" title="Status: Up" />;
}

function DeviceHandles({ borderClass = '!border-sky-400' }) {
  const base = `!w-2.5 !h-2.5 !bg-[#07090e] !border-2 ${borderClass} !rounded-full transition-transform hover:scale-125`;
  return (
    <>
      <Handle type="target" position={Position.Left} id="left" className={`${base} !-left-1.5`} />
      <Handle type="source" position={Position.Right} id="right" className={`${base} !-right-1.5`} />
      <Handle type="target" position={Position.Top} id="top" className={`${base} !-top-1.5`} />
      <Handle type="source" position={Position.Bottom} id="bottom" className={`${base} !-bottom-1.5`} />
    </>
  );
}

function DeviceNodeCard({ data, selected, badge, badgeClass, selectedBorder, defaultBorder, handleBorder, glyph, footerLeft, footerLeftClass, defaultSub }) {
  const isDown = String(data?.status || 'up').toLowerCase() === 'down';
  const isMismatch = !!data?.isMismatch;
  const ringClass = getConeRingClass(data);
  const dimClass = getConeDimClass(data);
  const borderClass = isDown
    ? 'border-rose-500/70'
    : isMismatch
    ? 'border-amber-500/70'
    : selected
    ? selectedBorder
    : defaultBorder;

  return (
    <div
      className={`px-3.5 py-2.5 rounded-xl border bg-[#0b0f17]/95 backdrop-blur-md min-w-[168px] transition-all duration-200 ${borderClass} ${ringClass} ${dimClass}`}
    >
      <DeviceHandles borderClass={isDown ? '!border-rose-500' : isMismatch ? '!border-amber-400' : handleBorder} />
      <div className="flex items-center gap-2.5">
        <div className="flex-shrink-0">{glyph}</div>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5">
            <h4 className="text-xs font-semibold text-white tracking-tight truncate">{data.label}</h4>
            <span className={`text-[9px] font-mono px-1.5 py-0.5 rounded border uppercase font-semibold leading-none ${badgeClass}`}>
              {badge}
            </span>
          </div>
          <span className="text-[10px] text-zinc-400 font-mono block mt-0.5 truncate">
            {data.model || defaultSub}
          </span>
        </div>
      </div>
      <NodeMetaTags data={data} />
      <div className="mt-2 pt-2 border-t border-white/10 flex items-center justify-between text-[10px] font-mono">
        <span className={`truncate max-w-[125px] ${isDown ? 'text-rose-400' : isMismatch ? 'text-amber-400 font-semibold' : footerLeftClass}`}>
          {isDown ? 'ADMIN DOWN' : footerLeft}
        </span>
        <StatusDot data={data} />
      </div>
    </div>
  );
}

function CiscoRouterNode({ data, selected }) {
  return (
    <DeviceNodeCard
      data={data}
      selected={selected}
      badge="RTR"
      badgeClass="bg-sky-500/10 text-sky-300 border-sky-500/30"
      selectedBorder="border-sky-400 ring-1 ring-sky-400/70"
      defaultBorder="border-white/10 hover:border-sky-400/50"
      handleBorder="!border-sky-400"
      glyph={<RouterDeviceGlyph className="w-10 h-10" />}
      footerLeft={data.ip || '192.168.1.1/24'}
      footerLeftClass="text-sky-400 font-medium"
      defaultSub="Cisco 4331 ISR"
    />
  );
}

function CiscoSwitchNode({ data, selected }) {
  return (
    <DeviceNodeCard
      data={data}
      selected={selected}
      badge="SW"
      badgeClass={data.isMismatch ? 'bg-amber-500/15 text-amber-300 border-amber-500/40' : 'bg-sky-500/10 text-sky-300 border-sky-500/25'}
      selectedBorder="border-sky-400 ring-1 ring-sky-400/70"
      defaultBorder="border-white/10 hover:border-sky-400/50"
      handleBorder="!border-sky-400"
      glyph={<SwitchDeviceGlyph isMismatch={data.isMismatch} className="w-12 h-8" />}
      footerLeft={data.vlan ? (String(data.vlan).startsWith('VLAN') || String(data.vlan).startsWith('Native') ? data.vlan : `VLAN ${data.vlan}`) : (data.ip || 'L2 Switch')}
      footerLeftClass="text-sky-300"
      defaultSub="Catalyst 2960"
    />
  );
}

function CiscoHostNode({ data, selected }) {
  return (
    <DeviceNodeCard
      data={data}
      selected={selected}
      badge="HOST"
      badgeClass="bg-emerald-500/10 text-emerald-300 border-emerald-500/30"
      selectedBorder="border-emerald-400 ring-1 ring-emerald-400/70"
      defaultBorder="border-white/10 hover:border-emerald-400/50"
      handleBorder="!border-emerald-400"
      glyph={<HostDeviceGlyph className="w-10 h-9" />}
      footerLeft={data.ip || '10.1.10.5/24'}
      footerLeftClass="text-emerald-400"
      defaultSub="Workstation PC"
    />
  );
}

function CiscoServerNode({ data, selected }) {
  return (
    <DeviceNodeCard
      data={data}
      selected={selected}
      badge="SRV"
      badgeClass="bg-sky-500/10 text-sky-300 border-sky-500/30"
      selectedBorder="border-sky-400 ring-1 ring-sky-400/70"
      defaultBorder="border-white/10 hover:border-sky-400/50"
      handleBorder="!border-sky-400"
      glyph={<ServerDeviceGlyph className="w-11 h-8" />}
      footerLeft={data.ip || '10.1.10.100'}
      footerLeftClass="text-sky-400"
      defaultSub="Enterprise Server"
    />
  );
}

function CiscoCloudNode({ data, selected }) {
  return (
    <DeviceNodeCard
      data={data}
      selected={selected}
      badge="WAN"
      badgeClass="bg-sky-500/10 text-sky-300 border-sky-500/30"
      selectedBorder="border-sky-400 ring-1 ring-sky-400/70"
      defaultBorder="border-white/10 hover:border-sky-400/50"
      handleBorder="!border-sky-400"
      glyph={<CloudDeviceGlyph className="w-11 h-8" />}
      footerLeft={data.ip || '203.0.113.1'}
      footerLeftClass="text-sky-400"
      defaultSub="ISP / Internet"
    />
  );
}

function CiscoAccessPointNode({ data, selected }) {
  return (
    <DeviceNodeCard
      data={data}
      selected={selected}
      badge="AP"
      badgeClass="bg-amber-500/10 text-amber-300 border-amber-500/30"
      selectedBorder="border-amber-400 ring-1 ring-amber-400/70"
      defaultBorder="border-white/10 hover:border-amber-400/50"
      handleBorder="!border-amber-400"
      glyph={<AccessPointDeviceGlyph className="w-10 h-9" />}
      footerLeft={data.ip || '10.1.10.20'}
      footerLeftClass="text-amber-400"
      defaultSub="Wireless AP"
    />
  );
}

function CiscoFirewallNode({ data, selected }) {
  return (
    <DeviceNodeCard
      data={data}
      selected={selected}
      badge="FW"
      badgeClass="bg-rose-500/10 text-rose-300 border-rose-500/30"
      selectedBorder="border-rose-400 ring-1 ring-rose-400/70"
      defaultBorder="border-white/10 hover:border-rose-400/50"
      handleBorder="!border-rose-400"
      glyph={<FirewallDeviceGlyph className="w-11 h-8" />}
      footerLeft={data.ip || '192.168.1.254'}
      footerLeftClass="text-rose-400"
      defaultSub="Security Appliance"
    />
  );
}



function BuildingZoneNode({ data }) {
  return (
    <div
      className="relative w-full h-full rounded-2xl border border-dashed border-white/10 bg-white/[0.015] pointer-events-none"
      style={{ width: data?.width, height: data?.height }}
    >
      <span className="absolute -top-2.5 left-4 px-2 text-[10px] font-mono uppercase tracking-wider text-zinc-500 bg-[#07090e]">
        {data?.label}
      </span>
    </div>
  );
}

export const twinNodeTypes = {
  ciscoRouter: CiscoRouterNode,
  ciscoSwitch: CiscoSwitchNode,
  ciscoHost: CiscoHostNode,
  ciscoServer: CiscoServerNode,
  ciscoCloud: CiscoCloudNode,
  ciscoAP: CiscoAccessPointNode,
  ciscoFirewall: CiscoFirewallNode,
  buildingZone: BuildingZoneNode,
};

export const DEVICE_PALETTE = [
  { type: 'ciscoRouter', label: 'Router', devType: 'Router', Icon: Network },
  { type: 'ciscoSwitch', label: 'Switch', devType: 'Switch', Icon: Network },
  { type: 'ciscoHost', label: 'Host', devType: 'Host', Icon: Laptop },
  { type: 'ciscoServer', label: 'Server', devType: 'Server', Icon: Server },
  { type: 'ciscoFirewall', label: 'Firewall', devType: 'Firewall', Icon: ShieldAlert },
  { type: 'ciscoAP', label: 'AP', devType: 'AP', Icon: Wifi },
  { type: 'ciscoCloud', label: 'WAN', devType: 'WAN', Icon: Cloud },
];

export const DEVICE_CONFIG_MAP = {
  ciscoRouter: { prefix: 'Router', devType: 'Router', defaultIp: '192.168.1.1', y: 90 },
  ciscoSwitch: { prefix: 'SW', devType: 'Switch', defaultIp: '', y: 240 },
  ciscoHost: { prefix: 'Host', devType: 'Host', defaultIp: '10.1.10.15', y: 410 },
  ciscoServer: { prefix: 'Server', devType: 'Server', defaultIp: '10.1.10.100', y: 410 },
  ciscoCloud: { prefix: 'WAN', devType: 'WAN', defaultIp: '203.0.113.1', y: 60 },
  ciscoAP: { prefix: 'AP', devType: 'AP', defaultIp: '10.1.10.20', y: 340 },
  ciscoFirewall: { prefix: 'FW', devType: 'Firewall', defaultIp: '192.168.1.254', y: 150 },
};

export function getUniqueDeviceIdentity(type, existingNodes) {
  const cfg = DEVICE_CONFIG_MAP[type] || { prefix: 'Dev', devType: 'Device', defaultIp: '10.1.1.1', y: 220 };
  const used = new Set();
  existingNodes.forEach((n) => {
    [n.id, n.data?.label, n.data?.rawId].forEach((v) => v && used.add(String(v).toLowerCase()));
  });
  let idx = 1;
  let label = `${cfg.prefix}-${idx}`;
  while (used.has(label.toLowerCase())) {
    idx += 1;
    label = `${cfg.prefix}-${idx}`;
  }
  return { cfg, label, id: label.toLowerCase(), idx };
}
