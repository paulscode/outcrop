// The draft lane: one column for each verify step of the answer being written, newest on the right.  The bottom square
// is the token the model wrote itself; above it, one filled square for each draft the step kept, and an outline for
// each place a draft could have filled (up to the drafts made a step).  Code fills its columns; prose leaves gaps,
// which is why code is answered twice as fast.  The steps are read from the stream: a step's tokens arrive together.

import { fixed, pct } from '@/lib/format'
import type { Step } from './TwinCards'

const COLS = 56
const CELL = 9
const GAP = 3

export function DraftLane({
  steps,
  draftMax,
  kept,
  drafted,
}: {
  steps: Step[]
  draftMax: number
  /** the drafts kept and made in this answer, from the engine's own timings, when it reports them */
  kept?: number | null
  drafted?: number | null
}) {
  const shown = steps.slice(-COLS)
  const rows = 1 + draftMax
  const w = COLS * (CELL + GAP)
  const h = rows * (CELL + GAP)
  const perStep = steps.length ? steps.reduce((a, s) => a + s.n, 0) / steps.length : null
  const keptShare = kept != null && drafted ? kept / drafted : null
  return (
    <div className="min-w-0">
      <svg
        viewBox={`0 0 ${w} ${h}`}
        className="h-12 w-full"
        preserveAspectRatio="xMaxYMid meet"
        role="img"
        aria-label={`the last ${shown.length} steps of this answer: ${perStep ? fixed(perStep, 1) : 0} tokens a step`}
      >
        {shown.map((s, i) => {
          const x = (COLS - shown.length + i) * (CELL + GAP)
          return Array.from({ length: rows }, (_, r) => {
            const y = h - (r + 1) * (CELL + GAP) + GAP
            const filled = r < s.n
            return (
              <rect
                key={`${s.t}-${r}`}
                x={x}
                y={y}
                width={CELL}
                height={CELL}
                rx={1.5}
                fill={filled ? 'var(--answer)' : 'none'}
                opacity={filled ? (r === 0 ? 1 : 0.62) : 1}
                stroke={filled ? 'none' : 'var(--line-strong)'}
                strokeWidth={filled ? 0 : 1}
              />
            )
          })
        })}
      </svg>
      <div className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px] text-muted">
        <span>
          <span className="num text-fg">{perStep ? fixed(perStep, 1) : '—'}</span> tokens a step
        </span>
        {keptShare !== null ? (
          <span>
            drafts kept <span className="num text-fg">{pct(keptShare)}</span>
          </span>
        ) : null}
        <span className="ml-auto text-[11px] text-faint">each column is one step: the token written, then the drafts kept</span>
      </div>
    </div>
  )
}
