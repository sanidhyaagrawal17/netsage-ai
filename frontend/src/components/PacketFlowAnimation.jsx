import React from 'react';
import { Player } from '@remotion/player';
import { useCurrentFrame, interpolate, spring, useVideoConfig } from 'remotion';

const DEFAULT_PATH_NODES = [
  { id: 'host-a', label: 'Host-A', type: 'host', sublabel: '10.1.10.5/24', isFault: false },
  { id: 'sw1', label: 'SW1', type: 'switch', sublabel: 'VLAN 10', isFault: false },
  { id: 'sw2', label: 'SW2', type: 'switch', sublabel: 'Native 99', isFault: true },
  { id: 'host-b', label: 'Host-B', type: 'host', sublabel: '10.1.10.6/24', isFault: false },
];

function getNodeBadge(type = '') {
  const t = String(type).toLowerCase();
  if (t.includes('router')) return 'RTR';
  if (t.includes('switch')) return 'SW';
  if (t.includes('server')) return 'SRV';
  if (t.includes('firewall') || t.includes('asa')) return 'FW';
  if (t.includes('cloud') || t.includes('wan')) return 'WAN';
  if (t.includes('ap') || t.includes('wifi')) return 'AP';
  return 'PC';
}

export const PacketFlowComposition = ({
  hasAnomaly = true,
  faultLabel = 'Switchport trunk native VLAN mismatch detected',
  pathNodes = DEFAULT_PATH_NODES,
  linkLabels = [],
  dropIndex = null,
  osiLayer = 'Data Link',
  protocolLabel = 'TCP:80',
  srcNode = null,
  midNodeA = null,
  midNodeB = null,
  dstNode = null,
}) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  // Support both new dynamic pathNodes[] and legacy 4-node props
  const resolvedNodes = React.useMemo(() => {
    if (Array.isArray(pathNodes) && pathNodes.length >= 2) {
      return pathNodes.slice(0, 8);
    }
    if (srcNode && dstNode) {
      return [
        { id: 'src', label: srcNode, type: 'host', sublabel: 'Source', isFault: false },
        ...(midNodeA ? [{ id: 'mid-a', label: midNodeA, type: 'switch', sublabel: 'Hop 1', isFault: false }] : []),
        ...(midNodeB ? [{ id: 'mid-b', label: midNodeB, type: 'switch', sublabel: 'Hop 2', isFault: hasAnomaly }] : []),
        { id: 'dst', label: dstNode, type: 'host', sublabel: 'Target', isFault: false },
      ];
    }
    return DEFAULT_PATH_NODES;
  }, [pathNodes, srcNode, midNodeA, midNodeB, dstNode, hasAnomaly]);

  const count = resolvedNodes.length;
  const width = 960;
  const height = 260;
  const padX = count <= 4 ? 110 : count <= 6 ? 80 : 62;
  const labelMax = count <= 4 ? 16 : count <= 6 ? 13 : 10;
  const nodeY = 104;
  const stepX = count > 1 ? (width - padX * 2) / (count - 1) : 0;

  const coords = resolvedNodes.map((n, idx) => ({
    ...n,
    x: padX + idx * stepX,
    y: nodeY,
  }));

  // Determine exact failing segment index [0 .. count - 2]
  const resolvedDropSeg = React.useMemo(() => {
    if (!hasAnomaly) return -1;
    if (typeof dropIndex === 'number' && dropIndex >= 0 && dropIndex < count - 1) {
      return dropIndex;
    }
    const faultIdx = coords.findIndex((c) => c.isFault);
    if (faultIdx > 0) return Math.min(faultIdx - 1, count - 2);
    return Math.max(0, Math.floor((count - 2) / 2));
  }, [hasAnomaly, dropIndex, coords, count]);

  // Compute packet travel path across segments
  const travelEndFrame = Math.round(durationInFrames * 0.66); // ~118 / 180
  const fadeStartFrame = Math.round(durationInFrames * 0.80);
  const fadeEndFrame = Math.round(durationInFrames * 0.94);

  const dropX =
    resolvedDropSeg >= 0 && resolvedDropSeg < count - 1
      ? (coords[resolvedDropSeg].x + coords[resolvedDropSeg + 1].x) / 2
      : coords[count - 1].x;

  const targetX = hasAnomaly ? dropX : coords[count - 1].x;
  const startX = coords[0].x;

  const packetX = interpolate(frame, [0, travelEndFrame], [startX, targetX], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });

  const packetOpacity =
    frame < fadeStartFrame
      ? 1
      : interpolate(frame, [fadeStartFrame, fadeEndFrame], [1, 0], {
          extrapolateLeft: 'clamp',
          extrapolateRight: 'clamp',
        });

  const isNearDrop = hasAnomaly && frame >= travelEndFrame - 10;
  const isDeliveredNearEnd = !hasAnomaly && frame >= travelEndFrame - 12;
  const packetColor = isNearDrop ? '#f43f5e' : isDeliveredNearEnd ? '#10b981' : '#38bdf8';

  const impactSpring = spring({
    frame: Math.max(0, frame - travelEndFrame),
    fps,
    config: { damping: 15, stiffness: 120 },
  });
  const shockwaveRadius = interpolate(impactSpring, [0, 1], [4, 48]);
  const shockwaveOpacity = interpolate(impactSpring, [0, 1], [0.85, 0]);

  const dropLabelPair =
    resolvedDropSeg >= 0 && resolvedDropSeg < count - 1
      ? `${coords[resolvedDropSeg].label} -> ${coords[resolvedDropSeg + 1].label}`
      : `${coords[0].label} -> ${coords[count - 1].label}`;

  return (
    <div
      style={{
        width: '100%',
        height: '100%',
        background: '#07090e',
        position: 'relative',
        overflow: 'hidden',
        fontFamily: 'system-ui, -apple-system, sans-serif',
      }}
    >
      {/* Subtle monochrome dot grid */}
      <svg width="100%" height="100%" style={{ position: 'absolute', inset: 0, opacity: 0.16 }} aria-hidden="true">
        <defs>
          <pattern id="netsage-flow-grid" width="28" height="28" patternUnits="userSpaceOnUse">
            <path d="M 28 0 L 0 0 0 28" fill="none" stroke="#475569" strokeWidth="0.5" />
          </pattern>
        </defs>
        <rect width="100%" height="100%" fill="url(#netsage-flow-grid)" />
      </svg>

      {/* Top HUD */}
      <div
        style={{
          position: 'absolute',
          top: 10,
          left: 18,
          right: 18,
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          zIndex: 10,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <div
            style={{
              width: 8,
              height: 8,
              borderRadius: '50%',
              background: hasAnomaly ? '#f43f5e' : '#10b981',
              boxShadow: `0 0 10px ${hasAnomaly ? '#f43f5e' : '#10b981'}`,
            }}
          />
          <span style={{ fontSize: 11, fontWeight: 700, color: '#e2e8f0', letterSpacing: 0.4 }}>
            {hasAnomaly ? `PACKET DROP AT ${dropLabelPair}` : `END-TO-END TRANSIT VERIFIED (${count} HOPS)`}
          </span>
          <span
            style={{
              fontSize: 10,
              padding: '2px 7px',
              borderRadius: 6,
              background: 'rgba(255,255,255,0.05)',
              color: '#94a3b8',
              border: '1px solid rgba(255,255,255,0.12)',
              fontFamily: 'monospace',
            }}
          >
            OSI {osiLayer}
          </span>
          <span
            style={{
              fontSize: 10,
              padding: '2px 7px',
              borderRadius: 6,
              background: 'rgba(56, 189, 248, 0.1)',
              color: '#38bdf8',
              border: '1px solid rgba(56, 189, 248, 0.25)',
              fontFamily: 'monospace',
            }}
          >
            {protocolLabel}
          </span>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 10, color: '#64748b', fontFamily: 'monospace' }}>
          <span>Frame {frame}/{durationInFrames}</span>
          <span>·</span>
          <span>{fps} FPS</span>
        </div>
      </div>

      {/* Main Dynamic N-Hop SVG Canvas */}
      <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} style={{ width: '100%', height: '100%' }} aria-hidden="true">
        {/* Links */}
        {coords.slice(0, -1).map((u, idx) => {
          const v = coords[idx + 1];
          const isDropSeg = hasAnomaly && idx === resolvedDropSeg;
          const isAfterDrop = hasAnomaly && idx > resolvedDropSeg;
          const midX = (u.x + v.x) / 2;
          const rawLinkLabel = linkLabels?.[idx] || (isDropSeg ? 'FAULT' : '');

          return (
            <g key={`seg-${idx}`}>
              <line
                x1={u.x}
                y1={u.y}
                x2={v.x}
                y2={v.y}
                stroke={isDropSeg ? '#f43f5e' : isAfterDrop ? '#1e293b' : hasAnomaly ? '#38bdf8' : '#10b981'}
                strokeWidth={isDropSeg ? 3.5 : 2.5}
                strokeDasharray={isDropSeg ? '8,5' : isAfterDrop ? '4,4' : 'none'}
                opacity={isAfterDrop ? 0.55 : 0.9}
              />
              {rawLinkLabel && (
                <g transform={`translate(${midX}, 76)`}>
                  <rect
                    x={-Math.min(72, Math.max(36, rawLinkLabel.length * 3.8 + 14))}
                    y="-10"
                    width={Math.min(144, Math.max(72, rawLinkLabel.length * 7.6 + 28))}
                    height="18"
                    rx="5"
                    fill="#090d16"
                    stroke={isDropSeg ? 'rgba(244,63,94,0.45)' : 'rgba(255,255,255,0.14)'}
                    strokeWidth="1"
                  />
                  <text
                    x="0"
                    y="2"
                    fill={isDropSeg ? '#fb7185' : '#94a3b8'}
                    fontSize="9"
                    fontWeight="bold"
                    fontFamily="monospace"
                    textAnchor="middle"
                  >
                    {rawLinkLabel.slice(0, count > 5 ? 11 : 18)}
                  </text>
                </g>
              )}
            </g>
          );
        })}

        {/* Impact / Delivery Pulse */}
        {frame >= travelEndFrame && frame < fadeEndFrame && (
          <g transform={`translate(${targetX}, ${nodeY})`}>
            <circle
              r={shockwaveRadius}
              fill="none"
              stroke={hasAnomaly ? '#f43f5e' : '#10b981'}
              strokeWidth="2.2"
              opacity={shockwaveOpacity}
            />
            <circle
              r={shockwaveRadius * 0.6}
              fill="none"
              stroke={hasAnomaly ? '#fb7185' : '#34d399'}
              strokeWidth="1.4"
              opacity={shockwaveOpacity * 0.8}
            />
          </g>
        )}

        {/* Hop progress bar */}
        <g transform="translate(18, 38)">
          <rect width={width - 36} height="3" rx="1.5" fill="#1e293b" />
          <rect
            width={Math.max(0, ((packetX - startX) / Math.max(1, coords[count - 1].x - startX)) * (width - 36))}
            height="3"
            rx="1.5"
            fill={hasAnomaly ? '#f43f5e' : '#38bdf8'}
          />
        </g>

        {/* Drop marker + callout at dropIndex */}
        {hasAnomaly && resolvedDropSeg >= 0 && (
          <g transform={`translate(${dropX}, ${nodeY})`}>
            <g stroke="#f43f5e" strokeWidth="3.5" strokeLinecap="round">
              <line x1="-9" y1="-9" x2="9" y2="9" />
              <line x1="-9" y1="9" x2="9" y2="-9" />
            </g>
            <g transform="translate(0, -44)" opacity={frame >= travelEndFrame - 20 ? 1 : 0.35}>
              <rect x="-62" y="-11" width="124" height="20" rx="10" fill="#2a0a12" stroke="#f43f5e" strokeWidth="1.2" />
              <text x="0" y="3" fill="#fb7185" fontSize="9.5" fontWeight="bold" fontFamily="monospace" textAnchor="middle">
                ✕ DROP · {String(coords[resolvedDropSeg].label).slice(0, 10)}
              </text>
            </g>
          </g>
        )}

        {/* Animated Packet */}
        {packetOpacity > 0 && (
          <g transform={`translate(${packetX}, ${nodeY})`} opacity={packetOpacity}>
            <circle r="15" fill={packetColor} opacity="0.2" />
            <circle r="8" fill={packetColor} />
            <g transform="translate(0, -24)">
              <rect x="-28" y="-9" width="56" height="16" rx="4" fill="#020617" stroke={packetColor} strokeWidth="1.2" />
              <text x="0" y="2" fill={packetColor} fontSize="8.5" fontWeight="bold" fontFamily="monospace" textAnchor="middle">
                {String(protocolLabel).slice(0, 8)}
              </text>
            </g>
          </g>
        )}

        {/* Dynamic Nodes */}
        {coords.map((node, idx) => {
          const isFaultNode = hasAnomaly && (node.isFault || idx === resolvedDropSeg + 1);
          const isUnreached = hasAnomaly && idx > resolvedDropSeg + 1;
          const isEndDelivered = !hasAnomaly && idx === count - 1;
          const badge = getNodeBadge(node.type);
          const stroke = isFaultNode
            ? '#f43f5e'
            : isEndDelivered
            ? '#10b981'
            : isUnreached
            ? '#334155'
            : '#38bdf8';

          return (
            <g key={node.id || idx} transform={`translate(${node.x}, ${node.y})`}>
              {badge === 'SW' || badge === 'SRV' || badge === 'FW' ? (
                <rect x="-21" y="-21" width="42" height="42" rx="8" fill="#0b1120" stroke={stroke} strokeWidth="2" />
              ) : (
                <circle r="21" fill="#0b1120" stroke={stroke} strokeWidth="2" />
              )}
              <text x="0" y="4" fill={stroke} fontSize="10" fontWeight="bold" fontFamily="monospace" textAnchor="middle">
                {badge}
              </text>
              <text x="0" y="38" fill="#f8fafc" fontSize="11" fontWeight="bold" textAnchor="middle">
                {String(node.label || node.id).slice(0, labelMax)}
              </text>
              <text
                x="0"
                y="53"
                fill={isFaultNode ? '#fb7185' : '#64748b'}
                fontSize="9.5"
                fontFamily="monospace"
                textAnchor="middle"
              >
                {String(node.sublabel || '').slice(0, labelMax + 4)}
              </text>
            </g>
          );
        })}
      </svg>

      {/* Bottom Status Strip */}
      <div
        style={{
          position: 'absolute',
          bottom: 10,
          left: 18,
          right: 18,
          background: hasAnomaly ? 'rgba(244, 63, 94, 0.10)' : 'rgba(16, 185, 129, 0.08)',
          border: `1px solid ${hasAnomaly ? 'rgba(244, 63, 94, 0.30)' : 'rgba(16, 185, 129, 0.25)'}`,
          borderRadius: 10,
          padding: '7px 14px',
          display: 'flex',
          alignItems: 'center',
          gap: 10,
        }}
      >
        <div
          style={{
            width: 18,
            height: 18,
            borderRadius: 5,
            background: hasAnomaly ? 'rgba(244, 63, 94, 0.2)' : 'rgba(16, 185, 129, 0.2)',
            color: hasAnomaly ? '#fb7185' : '#34d399',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            fontSize: 11,
            fontWeight: 'bold',
            flexShrink: 0,
          }}
        >
          {hasAnomaly ? '!' : '✓'}
        </div>
        <div style={{ overflow: 'hidden', display: 'flex', alignItems: 'center', gap: 10, minWidth: 0 }}>
          <span
            style={{
              color: hasAnomaly ? '#fb7185' : '#34d399',
              fontSize: 10,
              fontWeight: 700,
              fontFamily: 'monospace',
              whiteSpace: 'nowrap',
            }}
          >
            {hasAnomaly ? 'DROP DETECTED' : 'FORWARDING OK'}
          </span>
          <span
            style={{
              color: '#cbd5e1',
              fontSize: 10.5,
              fontFamily: 'monospace',
              whiteSpace: 'nowrap',
              overflow: 'hidden',
              textOverflow: 'ellipsis',
            }}
          >
            {faultLabel}
          </span>
        </div>
      </div>
    </div>
  );
};

export default function PacketFlowAnimation(props) {
  return (
    <div className="w-full rounded-2xl overflow-hidden border border-white/10 shadow-2xl bg-[#07090e]">
      <Player
        acknowledgeRemotionLicense
        muted
        component={PacketFlowComposition}
        inputProps={props}
        durationInFrames={180}
        fps={60}
        compositionWidth={960}
        compositionHeight={260}
        style={{
          width: '100%',
          height: '240px',
        }}
        autoPlay
        loop
      />
    </div>
  );
}
