// The prompt as the engine reads it: a row of cells, one per chunk (its prefill cap, 8,192 tokens), since it reads and
// reports a chunk at a time.  Read chunks are filled; the one being read fills at the estimated pace; the rest are
// outlined.  At rest, for the last answer: the chunks that came from the conversation cache in the memory colour, the
// ones it read in the reading colour (internal plan §3.0).  The same cell style as the dense model's draft lane.

import { cn, useReducedMotion } from '@/lib/utils'

const MAX_CELLS = 64

export function ReadingCells({
  total,
  cap,
  read,
  reused = 0,
  rest = false,
  className,
}: {
  total: number
  cap: number
  /** tokens read so far (an estimate between the engine's reports) */
  read: number
  /** at rest: tokens that came from the conversation cache */
  reused?: number
  /** the last answer's prompt, not one being read */
  rest?: boolean
  className?: string
}) {
  const reduced = useReducedMotion()
  // a very long prompt (a million-token preset) is drawn in as many chunks as fit, each standing for several
  const per = Math.max(cap, Math.ceil(total / MAX_CELLS / cap) * cap)
  const n = Math.max(1, Math.ceil(total / per))
  const cells = Array.from({ length: n }, (_, i) => {
    const lo = i * per
    const hi = Math.min(total, lo + per)
    const size = hi - lo
    const mem = Math.max(0, Math.min(size, reused - lo)) / size
    const done = Math.max(0, Math.min(size, read - lo)) / size
    return { mem, done }
  })
  return (
    <div className={cn('flex h-2.5 w-full gap-[3px]', className)} aria-hidden>
      {cells.map((c, i) => (
        <div key={i} className={cn('relative min-w-[3px] flex-1 overflow-hidden rounded-[2px] border', c.done >= 1 || c.mem >= 1 ? 'border-transparent' : 'border-line-strong')}>
          {c.mem > 0 ? (
            <div className="absolute inset-y-0 left-0" style={{ width: `${c.mem * 100}%`, background: 'var(--layer-5)' }} />
          ) : null}
          {c.done > c.mem ? (
            <div
              className={cn('absolute inset-y-0', !reduced && !rest && 'transition-[width] duration-1000 ease-linear')}
              style={{ left: `${c.mem * 100}%`, width: `${(c.done - c.mem) * 100}%`, background: 'var(--read)', opacity: rest ? 0.7 : 1 }}
            />
          ) : null}
        </div>
      ))}
    </div>
  )
}
