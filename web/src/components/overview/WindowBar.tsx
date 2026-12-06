// Its window (internal plan §3.4, after LocalMotion's WindowModule): the context as one bar.  While a request runs: its
// prompt, read so far and still to read, and what it has written; at rest, the last answer's prompt split into what came
// from the conversation cache and what was read, then what it wrote.  Against the preset's context.  Real figures only:
// a part that isn't known isn't drawn.  The slot keeps its height when there is nothing to show.

import { ctx, int, isNum } from '@/lib/format'

export interface WindowParts {
  /** the whole prompt, while how much of it came from memory isn't known yet (it is when the request ends) */
  prompt?: number | null
  kept?: number | null
  read?: number | null
  toRead?: number | null
  written?: number | null
}

/** The caption, in words (pure, for tests). */
export function windowWords(p: WindowParts, context: number): string {
  const bits: string[] = []
  if (isNum(p.prompt) && p.prompt > 0) bits.push(`${int(p.prompt)} in the prompt`)
  if (isNum(p.kept) && p.kept > 0) bits.push(`${int(p.kept)} from memory`)
  if (isNum(p.read) && p.read > 0) bits.push(`${int(p.read)} read`)
  if (isNum(p.toRead) && p.toRead > 0) bits.push(`${int(p.toRead)} to read`)
  if (isNum(p.written) && p.written > 0) bits.push(`${int(p.written)} written`)
  return bits.length ? `${bits.join(' · ')} · of ${ctx(context)}` : ''
}

export function WindowBar({ parts, context, rest = false }: { parts: WindowParts | null; context: number | null | undefined; rest?: boolean }) {
  const ok = parts && isNum(context) && context > 0
  const pct = (v: number | null | undefined) => (ok && isNum(v) && v > 0 ? Math.max(0.4, (v / (context as number)) * 100) : 0)
  const segs = ok
    ? [
        { k: 'prompt', w: pct(parts.prompt), bg: 'color-mix(in oklab, var(--read) 70%, transparent)', title: 'the prompt' },
        { k: 'kept', w: pct(parts.kept), bg: 'var(--layer-5)', title: 'from the conversation cache' },
        { k: 'read', w: pct(parts.read), bg: 'var(--read)', title: 'read' },
        { k: 'toRead', w: pct(parts.toRead), bg: 'color-mix(in oklab, var(--read) 30%, transparent)', title: 'still to read' },
        { k: 'written', w: pct(parts.written), bg: 'var(--answer)', title: 'written' },
      ].filter((s) => s.w > 0)
    : []
  const words = ok ? windowWords(parts, context as number) : ''
  return (
    <div className="mt-2 min-h-[26px]" data-window>
      {segs.length ? (
        <>
          <div className="flex h-1.5 w-full overflow-hidden rounded-full bg-panel-3" role="img" aria-label={`Its window: ${words}`}
            style={{ opacity: rest ? 0.7 : 1 }}>
            {segs.map((s) => (
              <div key={s.k} className="h-full transition-[width] duration-700" style={{ width: `${Math.min(100, s.w)}%`, background: s.bg }} title={s.title} />
            ))}
          </div>
          <p className="num mt-1 truncate text-[11px] text-faint">{words}</p>
        </>
      ) : null}
    </div>
  )
}
