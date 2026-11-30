// Context depth: for a dense model, what the memory strata are for Flash-Next.  The context is depth: a ruler over the
// whole context the model holds, the measured speed at each depth above it (dots where it was measured, a dashed line
// past the last measurement), a marker where this conversation is, and what reading more from here would cost.  Below,
// what fills each card and how little RAM the model needs: everything lives on the cards.

import { Gauge } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { compact, fixed, int } from '@/lib/format'
import { Panel, PanelHeader } from '../ui/misc'
import { Tip } from '../ui/menu'

export type Curve = Array<[number, number]> // [tokens already in the context, tokens a second]

export interface StripLayer {
  key: string
  label: string
  gib: number
  color: string
  note: string
}

/** The curve's value at `x`, linear between its points; past the last point, the last segment's slope (never below 1). */
export function at(curve: Curve, x: number): number {
  if (!curve.length) return 0
  if (x <= curve[0][0]) return curve[0][1]
  for (let i = 1; i < curve.length; i++) {
    const [x0, y0] = curve[i - 1]
    const [x1, y1] = curve[i]
    if (x <= x1) return y0 + ((x - x0) / (x1 - x0)) * (y1 - y0)
  }
  const n = curve.length
  if (n < 2) return curve[0][1]
  const [x0, y0] = curve[n - 2]
  const [x1, y1] = curve[n - 1]
  return Math.max(1, y1 + ((x - x1) / (x1 - x0)) * (y1 - y0))
}

/** Seconds to read `tokens` more, starting at depth `from`, at the prompt speed the curve gives for each depth. */
export function readSeconds(prompt: Curve, from: number, tokens: number): number {
  const step = 1024
  let s = 0
  for (let d = from; d < from + tokens; d += step) s += Math.min(step, from + tokens - d) / at(prompt, d + step / 2)
  return s
}

function duration(s: number): string {
  if (s < 90) return `${Math.round(s)} s`
  if (s < 5400) return `${Math.round(s / 60)} min`
  return `${fixed(s / 3600, 1)} h`
}

function Strip({ title, total, layers }: { title: string; total: number; layers: StripLayer[] }) {
  const used = layers.reduce((a, l) => a + l.gib, 0)
  return (
    <div className="min-w-0">
      <div className="mb-1 flex items-baseline justify-between text-[11px]">
        <span className="font-medium uppercase tracking-wider text-faint">{title}</span>
        <span className="num text-muted">
          {fixed(used, 1)} / {fixed(total, 0)} GiB
        </span>
      </div>
      <div className="flex h-3 overflow-hidden rounded-[3px] bg-panel-3">
        {layers.map((l) => (
          <Tip key={l.key} content={<span><span className="font-medium">{l.label}</span> · {fixed(l.gib, 1)} GiB<br />{l.note}</span>}>
            <span className="h-full border-r border-panel last:border-r-0" style={{ width: `${(l.gib / total) * 100}%`, background: l.color }} />
          </Tip>
        ))}
      </div>
    </div>
  )
}

export function ContextDepth({
  max,
  depth,
  decode,
  decodeDrafts,
  prompt,
  drafts,
  cards,
  ram,
}: {
  max: number
  depth: number
  decode: Curve
  decodeDrafts: Curve
  prompt: Curve
  drafts: boolean
  cards: Array<{ title: string; total: number; layers: StripLayer[] }>
  ram: { total: number; engine: number }
}) {
  // drawn at the width it is shown at, so its labels stay readable on a phone
  const box = useRef<HTMLDivElement>(null)
  const [W, setW] = useState(560)
  useEffect(() => {
    const el = box.current
    if (!el) return
    const ro = new ResizeObserver(([e]) => setW(Math.max(280, Math.round(e.contentRect.width))))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  const narrow = W < 440
  const H = narrow ? 150 : 130
  const padL = 30
  const padB = 22
  const top = Math.max(...decodeDrafts.map((p) => p[1]), ...decode.map((p) => p[1])) * 1.15
  // a square-root ruler: most conversations sit in the first tens of thousands of tokens, and still the whole context fits
  const x = (t: number) => padL + Math.sqrt(Math.max(0, t) / max) * (W - padL - 34)
  const y = (v: number) => H - padB - (v / top) * (H - padB - 8)
  const path = (c: Curve, to: number) => {
    const pts: Array<[number, number]> = []
    for (let i = 0; i <= 200; i++) {
      const t = c[0][0] + (to - c[0][0]) * (i / 200) ** 2      // dense where the square-root ruler is wide
      pts.push([t, at(c, t)])
    }
    pts.push([to, at(c, to)])
    return pts.map(([a, b], i) => `${i ? 'L' : 'M'}${x(a).toFixed(1)},${y(b).toFixed(1)}`).join(' ')
  }
  const lastDraft = decodeDrafts[decodeDrafts.length - 1][0]
  const lastPlain = decode[decode.length - 1][0]
  const main = drafts ? decodeDrafts : decode
  const here = at(main, Math.min(depth, drafts ? lastDraft : max))
  const more = 100_000
  const eta = readSeconds(prompt, depth, Math.min(more, max - depth))
  const ticks = narrow ? [0, 32768, 131072, max] : [0, 8192, 32768, 65536, 131072, max]
  return (
    <Panel className="h-full">
      <PanelHeader
        icon={<Gauge />}
        title="Context depth"
        meta={`${compact(max)} tokens fit on the cards · answers slow down as a conversation grows`}
      />
      <div className="grid gap-4 p-4">
        <div ref={box} className="min-w-0">
        <svg viewBox={`0 0 ${W} ${H}`} width={W} height={H} className="block" role="img" aria-label={`answer speed against the context already used; this conversation is at ${int(depth)} tokens`}>
          {[0.5, 1].map((f) => (
            <line key={f} x1={padL} x2={W - 6} y1={y(top * f / 1.15)} y2={y(top * f / 1.15)} stroke="var(--line)" strokeDasharray="2 4" />
          ))}
          {/* without drafts: measured to 190K, dashed to the end */}
          <path d={path(decode, lastPlain)} fill="none" stroke="var(--fg-faint)" strokeWidth={1.25} />
          <path d={`M${x(lastPlain)},${y(at(decode, lastPlain))} L${x(max)},${y(at(decode, max))}`} fill="none" stroke="var(--fg-faint)" strokeWidth={1.25} strokeDasharray="3 3" />
          {/* with drafts: measured to 48K only */}
          <path d={`${path(decodeDrafts, lastDraft)} L${x(lastDraft)},${y(0)} L${x(0)},${y(0)} Z`} fill="var(--answer-bg)" stroke="none" />
          <path d={path(decodeDrafts, lastDraft)} fill="none" stroke="var(--answer)" strokeWidth={2} />
          {[...decode, ...decodeDrafts].map(([a, b], i) => (
            <circle key={i} cx={x(a)} cy={y(b)} r={2.5} fill="var(--panel)" stroke={i < decode.length ? 'var(--fg-faint)' : 'var(--answer)'} strokeWidth={1.5} />
          ))}
          <text x={x(lastDraft) + 6} y={y(at(decodeDrafts, lastDraft)) - 4} className="fill-[var(--answer)] text-[10px]">{narrow ? 'with drafts' : `with drafts (measured to ${compact(lastDraft)})`}</text>
          <text x={x(lastPlain) - 4} y={y(at(decode, lastPlain)) - 6} textAnchor="end" className="fill-[var(--fg-faint)] text-[10px]">without</text>
          {/* the ruler */}
          <line x1={padL} x2={W - 6} y1={H - padB} y2={H - padB} stroke="var(--line-strong)" />
          {ticks.map((t) => (
            <g key={t}>
              <line x1={x(t)} x2={x(t)} y1={H - padB} y2={H - padB + 4} stroke="var(--line-strong)" />
              <text x={x(t)} y={H - 6} textAnchor="middle" className="fill-[var(--fg-faint)] text-[10px]">{t ? `${Math.round(t / 1024)}K` : '0'}</text>
            </g>
          ))}
          <text x={4} y={y(top / 1.15) + 3} className="fill-[var(--fg-faint)] text-[10px]">{Math.round(top / 1.15)}</text>
          <text x={4} y={y(0)} className="fill-[var(--fg-faint)] text-[10px]">tok/s</text>
          {/* this conversation */}
          <line x1={x(depth)} x2={x(depth)} y1={6} y2={H - padB} stroke="var(--read)" strokeWidth={1.5} />
          <circle cx={x(depth)} cy={y(here)} r={4} fill="var(--read)" />
          <text x={x(depth) + 7} y={14} className="fill-[var(--read)] text-[11px] font-medium">this conversation</text>
        </svg>
        </div>
        <div className="grid gap-x-6 gap-y-1 text-[13px] sm:grid-cols-3">
          <div>
            <span className="num text-fg">{int(depth)}</span> <span className="text-muted">tokens deep</span>
          </div>
          <div>
            <span className="num text-fg">{fixed(here, 1)}</span> <span className="text-muted">tok/s expected here</span>
          </div>
          <div>
            <span className="text-muted">reading <span className="num">{int(Math.min(more, max - depth))}</span> more takes</span>{' '}
            <span className="num text-fg">about {duration(eta)}</span>
          </div>
        </div>
        <div className="grid gap-3 border-t border-line pt-3 sm:grid-cols-3">
          {cards.map((c) => (
            <Strip key={c.title} title={c.title} total={c.total} layers={c.layers} />
          ))}
          <Strip
            title="RAM"
            total={ram.total}
            layers={[{ key: 'engine', label: 'The engine', gib: ram.engine, color: 'var(--layer-7)', note: 'Everything else the model needs is on the cards: the RAM is free for other services.' }]}
          />
        </div>
      </div>
    </Panel>
  )
}
