// Twin cards: two GPUs that run one model together (a tensor split: every token goes through every layer on both).
// Each card shows its own load, memory, temperature and power; the link between them pulses once for every verify
// step the engine takes, and a step that kept drafts carries a bigger pulse, so the two cards are seen working as one.

import { Cpu } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { fixed, isNum } from '@/lib/format'
import { cn, useReducedMotion } from '@/lib/utils'
import { Panel, PanelHeader } from '../ui/misc'
import { Bar, Sparkline } from '../viz/basic'

export interface CardNow {
  name: string
  util: number | null
  memUsedMib: number | null
  memTotalMib: number | null
  temp: number | null
  power: number | null
  smMhz: number | null
  utilHistory: Array<number | null>
}

/** A verify step: when it ended (seconds, on the same clock as `now`) and how many tokens it wrote. */
export interface Step {
  t: number
  n: number
}

const HOT = 80

function OneCard({ c, label, align }: { c: CardNow; label: string; align: 'left' | 'right' }) {
  const hot = isNum(c.temp) && c.temp >= HOT
  return (
    <div className={cn('min-w-0', align === 'right' && 'text-right')}>
      <div className="text-[11px] font-medium uppercase tracking-wider text-faint">{label}</div>
      <div className="num mt-1 text-[28px] font-light leading-none tracking-tight text-fg">
        {isNum(c.util) ? c.util : '—'}
        <span className="ml-0.5 text-sm text-muted">%</span>
      </div>
      <Sparkline
        values={c.utilHistory}
        width={120}
        height={22}
        max={100}
        color="var(--answer)"
        className={cn('mt-1.5 w-full', align === 'right' && 'scale-x-[-1]')}
        label={`${label} load, the last minute`}
      />
      <div className="mt-2.5">
        <Bar
          value={c.memUsedMib}
          max={c.memTotalMib || 1}
          color="var(--layer-1)"
          height={5}
          label={`${label} memory`}
        />
        <div className="num mt-1 text-[11px] text-muted">
          {isNum(c.memUsedMib) ? fixed(c.memUsedMib / 1024, 1) : '—'} / {isNum(c.memTotalMib) ? fixed(c.memTotalMib / 1024, 0) : '—'} GiB
        </div>
      </div>
      <div className="num mt-1.5 text-[11px] text-muted">
        <span className={cn(hot && 'text-warn')}>{isNum(c.temp) ? `${c.temp} °C` : '—'}</span>
        {' · '}
        {isNum(c.power) ? `${Math.round(c.power)} W` : '—'}
      </div>
    </div>
  )
}

interface Pulse {
  id: number
  born: number
  n: number
}

/** The link: a pulse for each step, travelling between the cards; its size is the tokens the step wrote. */
function Link({ steps, now, draftMax }: { steps: Step[] | null; now: number; draftMax: number }) {
  const reduced = useReducedMotion()
  const [pulses, setPulses] = useState<Pulse[]>([])
  const seen = useRef(0)
  useEffect(() => {
    if (!steps) return
    // new steps since the last render become pulses; old ones fade out after 0.6 s
    const fresh = steps.filter((s) => s.t > seen.current && s.t <= now)
    if (fresh.length) seen.current = fresh[fresh.length - 1].t
    setPulses((p) => [
      ...p.filter((x) => now - x.born < 0.6),
      ...fresh.map((s) => ({ id: s.t, born: s.t, n: s.n })),
    ])
  }, [steps, now])
  const recent = (steps ?? []).filter((s) => now - s.t < 2 && s.t <= now)
  const rate = recent.length / 2
  return (
    <div className="flex w-16 shrink-0 flex-col items-center justify-center" aria-hidden>
      <svg viewBox="0 0 64 120" className="h-28 w-16">
        <line x1="4" y1="60" x2="60" y2="60" stroke="var(--line-strong)" strokeWidth="1.5" />
        <line x1="4" y1="54" x2="60" y2="54" stroke="var(--line)" strokeWidth="1" />
        <line x1="4" y1="66" x2="60" y2="66" stroke="var(--line)" strokeWidth="1" />
        {reduced
          ? null
          : pulses.map((p) => {
              const age = Math.min(1, (now - p.born) / 0.6)
              const x = 4 + age * 56
              const r = 2 + (p.n / (1 + draftMax)) * 4
              return (
                <circle key={p.id} cx={x} cy={60} r={r} fill="var(--answer)" opacity={1 - age * 0.85}>
                  <title>{p.n} tokens</title>
                </circle>
              )
            })}
      </svg>
      {steps ? (
        <div className="num -mt-3 text-center text-[11px] leading-tight text-muted">
          {rate ? fixed(rate, 1) : '0'}
          <div className="text-[10px] text-faint">steps/s</div>
        </div>
      ) : null}
    </div>
  )
}

export function TwinCards({
  cards,
  steps,
  now,
  draftMax,
  model,
  footer = 'every token goes through every layer on both cards',
  oneCard = false,
}: {
  cards: [CardNow, CardNow]
  /** the verify steps to pulse on the link (a dense model's); null: no steps to show (a layer split) */
  steps: Step[] | null
  now: number
  draftMax: number
  model: string
  footer?: string
  /** the model runs on the first card alone (Qwen4 on a two-card server) */
  oneCard?: boolean
}) {
  const [a, b] = cards
  const total = (isNum(a.power) ? a.power : 0) + (isNum(b.power) ? b.power : 0)
  return (
    <Panel className="h-full">
      <PanelHeader icon={<Cpu />} title="GPUs" meta={`${oneCard ? 'two cards, the model on one' : 'two cards, one model'} · ${model}`} />
      <div className="flex items-stretch gap-2 p-4">
        <OneCard c={a} label="GPU A" align="left" />
        <Link steps={steps} now={now} draftMax={draftMax} />
        <OneCard c={b} label="GPU B" align="right" />
      </div>
      <div className="flex items-center justify-between gap-3 border-t border-line px-4 py-2 text-[11px] text-muted">
        <span>{footer}</span>
        <span className="num shrink-0">{total ? `${Math.round(total)} W together` : ''}</span>
      </div>
    </Panel>
  )
}
