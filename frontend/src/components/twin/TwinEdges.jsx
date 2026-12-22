// TwinEdges.jsx - status-styled edges with label pill and native SVG on-canvas packet flow.
import React from 'react';
import { BaseEdge, EdgeLabelRenderer, getSmoothStepPath } from '@xyflow/react';

function edgeTone(data) {
  const status = String(data?.status || 'up').toLowerCase();
  if (status === 'down') return { color: '#fb7185', dash: '8 6', width: 2.5, text: 'text-rose-300', border: 'border-rose-500/50' };
  if (status === 'mismatch' || data?.inCone) return { color: '#fbbf24', dash: status === 'mismatch' ? '6 4' : undefined, width: 2.5, text: 'text-amber-300', border: 'border-amber-500/50' };
  if (data?.isTrunk || data?.is_trunk) return { color: '#38bdf8', width: 2, text: 'text-sky-300', border: 'border-sky-500/30' };
  return { color: '#34d399', width: 2, text: 'text-emerald-300', border: 'border-emerald-500/30' };
}

export function edgeLabelText(data, fallback) {
  const status = String(data?.status || 'up').toLowerCase();
  if (status === 'down') return 'LINK DOWN';
  if (data?.label) return data.label;
  if (fallback) return fallback;
  if (data?.isTrunk || data?.is_trunk) return `802.1Q · N:${data?.native_vlan ?? data?.nativeVlan ?? 1}`;
  return '';
}

function TwinEdge({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data, selected, label }) {
  const [edgePath, labelX, labelY] = getSmoothStepPath({
    sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, borderRadius: 14,
  });
  const tone = edgeTone(data);
  const text = edgeLabelText(data, typeof label === 'string' ? label : '');
  const walk = data?.walkHighlight;
  const flowing = (walk === 'delivered' || walk === 'dropped') && data?.walkPlaying !== false;
  const dropped = walk === 'dropped';
  const pathId = `twin-path-${id}`;
  const dotColor = dropped ? '#fb7185' : '#34d399';
  const stroke = walk ? dotColor : tone.color;

  return (
    <g className={data?.coneDimmed ? 'opacity-25' : ''}>
      <path id={pathId} d={edgePath} fill="none" stroke="none" />
      {selected && <BaseEdge path={edgePath} style={{ stroke: '#fff', strokeWidth: 6, opacity: 0.12 }} />}
      <BaseEdge
        path={edgePath}
        style={{
          stroke, strokeWidth: walk ? 3 : tone.width, strokeDasharray: tone.dash,
          filter: walk ? `drop-shadow(0 0 4px ${dotColor})` : undefined,
        }}
      />
      {flowing && (
        <circle r="4.5" fill={dotColor} style={{ filter: `drop-shadow(0 0 6px ${dotColor})` }}>
          <animateMotion
            dur="1.6s"
            repeatCount="indefinite"
            keyPoints={data?.walkReverse ? '1;0' : dropped ? '0;0.55' : '0;1'}
            keyTimes="0;1"
            calcMode="linear"
          >
            <mpath href={`#${pathId}`} />
          </animateMotion>
        </circle>
      )}
      <EdgeLabelRenderer>
        {text && (
          <div
            style={{ transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)` }}
            className={`absolute pointer-events-auto nodrag nopan px-1.5 py-0.5 rounded-md border bg-[#090d16]/95 text-[9px] font-mono font-semibold leading-none ${tone.text} ${tone.border} ${selected ? 'ring-1 ring-white/40' : ''}`}
          >
            {text}
          </div>
        )}
        {dropped && (
          <div
            style={{ transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY - 20}px)` }}
            className="absolute pointer-events-none px-2 py-0.5 rounded-full bg-rose-500/20 border border-rose-400/70 text-rose-200 text-[10px] font-mono font-bold animate-pulse"
          >
            ✕ DROP
          </div>
        )}
      </EdgeLabelRenderer>
    </g>
  );
}

export const twinEdgeTypes = { cisco: TwinEdge, ciscoEdge: TwinEdge, default: TwinEdge };
export default TwinEdge;
