"use client";

import { useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { formatTick, type LatencyScale, linearTicks } from "@/components/LatencyScatter";
import { effortLabel, REASONING_BAR_COLORS, REASONING_LABELS } from "@/lib/constants";
import type { ReasoningReported, SpeedSeries } from "@/lib/types";
import { formatDate, formatLatency } from "@/lib/utils";

const LEFT = 44;
const RIGHT = 14;
const TOP = 10;
const BOTTOM = 36;
const DOT_R = 2.2;
// How close the pointer must be to a dot to pick it up.
const HIT_RADIUS = 20;
const LINE_STEPS = 80;

function formatTokenTick(n: number): string {
  return n >= 1000 ? `${Number((n / 1000).toFixed(1))}k` : `${n}`;
}

/** Position along an axis, 0 to 1, with the ticks to draw. Log axes run between powers of ten. */
function axis(values: number[], scale: LatencyScale) {
  const max = values.reduce((a, b) => Math.max(a, b), 1);
  if (scale === "linear") {
    const ticks = linearTicks(max);
    // Keep the largest value inside the plot.
    if (ticks[ticks.length - 1] < max) ticks.push(2 * ticks[ticks.length - 1] - ticks[ticks.length - 2]);
    const top = ticks[ticks.length - 1];
    return { ticks, start: 0, end: top, at: (v: number) => v / top };
  }
  const min = Math.max(values.reduce((a, b) => Math.min(a, b), Infinity), 1);
  const lo = Math.floor(Math.log10(min));
  const hi = Math.max(Math.ceil(Math.log10(max)), lo + 1);
  return {
    ticks: Array.from({ length: hi - lo + 1 }, (_, i) => Math.pow(10, lo + i)),
    start: Math.pow(10, lo),
    end: Math.pow(10, hi),
    at: (v: number) => (Math.log10(Math.max(v, Math.pow(10, lo))) - lo) / (hi - lo),
  };
}

/** Latency against output tokens. The fitted line is straight on linear axes and bends into the start-up time on log ones. */
export default function SpeedScatter({
  series,
  scale,
  width = 560,
  height = 250,
}: {
  series: SpeedSeries;
  scale: LatencyScale;
  // SVG user units; the chart scales to its container's width.
  width?: number;
  height?: number;
}) {
  const router = useRouter();
  const svgRef = useRef<SVGSVGElement>(null);
  const [hover, setHover] = useState<number | null>(null);
  const plotW = width - LEFT - RIGHT;
  const plotH = height - TOP - BOTTOM;

  const geometry = useMemo(() => {
    const { points } = series;
    const fit = series.fit?.line;
    const xAxis = axis(points.map((p) => p[3]), scale);
    const yAxis = axis(points.map((p) => p[4]), scale);
    const x = (tokens: number) => LEFT + plotW * xAxis.at(tokens);
    const y = (ms: number) => TOP + plotH * (1 - yAxis.at(ms));

    // One path per colour: thousands of separate dots would make the page sluggish.
    const dots: Record<ReasoningReported, string> = { yes: "", no: "", unknown: "" };
    const xs: number[] = [];
    const ys: number[] = [];
    for (const p of points) {
      const px = Math.round(x(p[3]) * 10) / 10;
      const py = Math.round(y(p[4]) * 10) / 10;
      xs.push(px);
      ys.push(py);
      dots[p[5]] += `M${px - DOT_R} ${py}a${DOT_R} ${DOT_R} 0 1 0 ${2 * DOT_R} 0a${DOT_R} ${DOT_R} 0 1 0 ${-2 * DOT_R} 0`;
    }

    let line = "";
    if (fit) {
      for (let i = 0; i <= LINE_STEPS; i++) {
        const f = i / LINE_STEPS;
        const tokens =
          scale === "linear" ? f * xAxis.end : xAxis.start * Math.pow(xAxis.end / xAxis.start, f);
        const ms = fit.startup + fit.per_token * tokens;
        if (ms < yAxis.start || ms > yAxis.end) continue;
        line += `${line ? "L" : "M"}${x(tokens).toFixed(1)} ${y(ms).toFixed(1)}`;
      }
    }
    // Zero tokens is the left edge on linear axes; log ones never reach it.
    const startupY = fit && fit.startup > yAxis.start ? y(fit.startup) : null;
    return { x, y, xAxis, yAxis, dots, xs, ys, line, startupY };
  }, [series, scale, plotW, plotH]);

  function nearest(event: React.MouseEvent<SVGSVGElement>): number | null {
    const rect = svgRef.current?.getBoundingClientRect();
    if (!rect) return null;
    const px = ((event.clientX - rect.left) * width) / rect.width;
    const py = ((event.clientY - rect.top) * height) / rect.height;
    let best: number | null = null;
    let bestDistance = HIT_RADIUS * HIT_RADIUS;
    for (let i = 0; i < geometry.xs.length; i++) {
      const distance = (geometry.xs[i] - px) ** 2 + (geometry.ys[i] - py) ** 2;
      if (distance < bestDistance) {
        bestDistance = distance;
        best = i;
      }
    }
    return best;
  }

  const hovered = hover !== null ? series.points[hover] : undefined;
  const hoverX = hover !== null ? geometry.xs[hover] : 0;
  const hoverY = hover !== null ? geometry.ys[hover] : 0;

  return (
    <div className="relative">
      <svg
        ref={svgRef}
        viewBox={`0 0 ${width} ${height}`}
        className={`w-full ${hovered ? "cursor-pointer" : ""}`}
        role="img"
        aria-label={`Latency against output tokens for ${series.model ?? "all models"}${series.effort && series.effort !== "none" ? ` at ${series.effort} effort` : ""}, ${series.n} requests`}
        onMouseMove={(event) => setHover(nearest(event))}
        onMouseLeave={() => setHover(null)}
        onClick={() => hovered && router.push(`/traces/${hovered[0]}`)}
      >
        {geometry.yAxis.ticks.map((tick) => (
          <g key={tick}>
            <line x1={LEFT} x2={LEFT + plotW} y1={geometry.y(tick)} y2={geometry.y(tick)} stroke="#e4e4e7" />
            <text x={LEFT - 6} y={geometry.y(tick) + 3} textAnchor="end" fontSize={10} className="fill-zinc-500">
              {tick === 0 ? "0" : formatTick(tick)}
            </text>
          </g>
        ))}
        <line x1={LEFT} x2={LEFT + plotW} y1={TOP + plotH} y2={TOP + plotH} stroke="#a1a1aa" />
        {geometry.xAxis.ticks.map((tick) => (
          <text
            key={tick}
            x={geometry.x(tick)}
            y={TOP + plotH + 13}
            textAnchor="middle"
            fontSize={10}
            className="fill-zinc-500"
          >
            {formatTokenTick(tick)}
          </text>
        ))}
        <text x={LEFT + plotW / 2} y={height - 4} textAnchor="middle" fontSize={10} className="fill-zinc-500">
          output tokens
        </text>

        {(Object.keys(geometry.dots) as ReasoningReported[]).map((r) => (
          <path key={r} d={geometry.dots[r]} fill={REASONING_BAR_COLORS[r]} fillOpacity={0.45} />
        ))}
        {/* A white edge keeps the line readable where the dots are dense */}
        <path d={geometry.line} fill="none" stroke="#fff" strokeWidth={4} strokeOpacity={0.8} />
        <path d={geometry.line} fill="none" stroke="#18181b" strokeWidth={1.75} data-fit />
        {geometry.startupY !== null && (
          <circle cx={LEFT} cy={geometry.startupY} r={4} fill="#fff" stroke="#18181b" strokeWidth={1.75} data-startup />
        )}
        {hovered && <circle cx={hoverX} cy={hoverY} r={5} fill="none" stroke="#18181b" strokeWidth={1.5} />}
      </svg>

      {hovered && (
        <div
          className="absolute z-10 pointer-events-none rounded border border-zinc-200 bg-white px-2 py-1 text-xs shadow-sm whitespace-nowrap"
          style={{
            left: `${(hoverX / width) * 100}%`,
            top: `${(hoverY / height) * 100}%`,
            transform: `translate(${hoverX > width / 2 ? "calc(-100% - 10px)" : "10px"}, -50%)`,
          }}
        >
          <div className="font-medium text-zinc-900">
            {formatLatency(hovered[4])} · {hovered[3].toLocaleString()} tokens out
          </div>
          <div className="font-mono text-zinc-700">{hovered[7]}</div>
          <div className="text-zinc-500">
            {hovered[2]?.toLocaleString() ?? "—"} tokens in · effort: {effortLabel(hovered[6])} ·{" "}
            {REASONING_LABELS[hovered[5]]}
          </div>
          <div className="text-zinc-500">
            {formatDate(new Date(hovered[1]).toISOString())} · trace {hovered[0]}
          </div>
        </div>
      )}
    </div>
  );
}
