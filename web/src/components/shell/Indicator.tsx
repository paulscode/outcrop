// The header's indicator (internal plan §3.2, after LocalMotion's): on every page, what the server is doing in its colour,
// a ring for progress with a known end (a prompt read, a switch), and how many requests run and wait.  Pressed, it opens
// the peek: the Overview's "Now" in small, with the answer's last lines when they are shown live, without leaving the
// page.  Radix's popover closes it with Escape or a click outside and gives focus back to the indicator; a change of
// page closes it too.  Its figures are the ones every page has (lib/figures.ts): nothing more is asked of the server.

import { Link, useRouterState } from '@tanstack/react-router'
import { ArrowUpRight } from 'lucide-react'
import { useEffect, useState } from 'react'
import { toneText, toneVar } from '@/lib/engine'
import { useNowFigure } from '@/lib/figures'
import { packLabel, ctx } from '@/lib/format'
import { usePresets, useServerState } from '@/lib/queries'
import { cn } from '@/lib/utils'
import { tail, toolWords, useWords } from '@/lib/words'
import { activeRid } from '@/lib/requests'
import { riverStore } from '@/lib/live'
import { useStore } from '@/lib/store'
import { Popover, PopoverContent, PopoverTrigger } from '../ui/menu'
import { Ring } from '../viz/basic'

export function Indicator() {
  const f = useNowFigure()
  const [open, setOpen] = useState(false)
  const path = useRouterState({ select: (s) => s.location.pathname })
  useEffect(() => setOpen(false), [path])
  const busy = f.key === 'reading' || f.key === 'thinking' || f.key === 'answering' || f.key === 'switching'
  const color = f.lost ? 'var(--fg-faint)' : toneVar[f.tone]
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          className="inline-flex h-8 items-center gap-2 rounded-full border border-line-strong bg-panel-2 px-2.5 text-xs font-medium hover:bg-panel-3"
          data-testid="indicator"
        >
          {/* its name is what it shows, with words for screen readers around it (axe: label-content-name-mismatch) */}
          <span className="sr-only">Now: </span>
          {f.fraction !== null ? (
            <Ring fraction={f.fraction} size={16} stroke={2.5} color={color} />
          ) : (
            <span className={cn('size-2 rounded-full', !busy && !f.lost && 'animate-[pulse_3s_ease-in-out_infinite]')} style={{ background: color }} aria-hidden />
          )}
          <span className={cn('hidden sm:inline', f.lost ? 'text-faint' : toneText[f.tone])}>{f.key === 'idle' ? 'Idle' : f.label.split(' ')[0]}</span>
          {f.figure ? <span className="num text-muted">{f.figure}</span> : null}
          {f.waiting ? (
            <span className="num rounded-full bg-panel-3 px-1.5 text-[10.5px] text-fg">
              +{f.waiting}
              <span className="sr-only"> waiting</span>
            </span>
          ) : null}
          <span className="sr-only">: {f.label}. Open a short view of it</span>
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-[min(22rem,calc(100vw-1.5rem))] p-4">
        <Peek onClose={() => setOpen(false)} />
      </PopoverContent>
    </Popover>
  )
}

/** The Overview's "Now", in short. */
function Peek({ onClose }: { onClose: () => void }) {
  const f = useNowFigure()
  const { data: st } = useServerState()
  const { data: presets } = usePresets()
  const river = useStore(riverStore)
  const words = useWords()
  const rid = activeRid(river)
  const active = rid ? river.inflight[rid] : null
  const mine = rid ? words.live[rid] : null
  const preset = presets?.presets.find((p) => p.name === st?.server.preset)
  const tool = toolWords(mine?.tool)
  const text = mine ? mine.answer || mine.thinking : ''
  return (
    <div className="grid gap-3" role="group" aria-label="Now, in short" data-peek>
      <p className={cn('flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.14em]', f.lost ? 'text-faint' : toneText[f.tone])}>
        <span className="size-2 rounded-full" style={{ background: f.lost ? 'var(--fg-faint)' : toneVar[f.tone] }} aria-hidden />
        {f.label}
      </p>
      <div className="flex items-baseline gap-3">
        <span className={cn('num text-[28px] font-light leading-none', f.lost ? 'text-faint' : 'text-fg')}>
          {f.figure ?? (f.key === 'idle' ? 'Ready' : '—')}
        </span>
        {active ? <span className="truncate text-[13px] text-muted">for {active.app ?? 'an app'}</span> : null}
      </div>
      {/* the answer's last lines, when its words are shown live */}
      {text || tool ? (
        <div className="rounded-md border border-line bg-panel-2/60 px-2.5 py-1.5 text-[12px] leading-snug" aria-hidden>
          {tool ? <p className="mb-1 truncate text-[11px] text-fg">{tool}</p> : null}
          {text ? <p className={cn('line-clamp-2 break-words', mine?.answer ? 'text-fg' : 'italic text-muted')}>{tail(text, 160)}</p> : null}
        </div>
      ) : null}
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-[12.5px]">
        <dt className="text-muted">Preset</dt>
        <dd className="truncate">
          {st?.server.preset ?? 'none running'}
          {preset ? <span className="num text-muted"> · {packLabel(preset)} · {ctx(preset.context)}</span> : null}
        </dd>
        <dt className="text-muted">Requests</dt>
        <dd className="num">
          {f.running} running · {f.waiting} waiting
        </dd>
      </dl>
      <Link to="/" onClick={onClose} className="inline-flex items-center gap-1 text-[13px] font-medium hover:underline">
        Open the Overview <ArrowUpRight className="size-3.5" aria-hidden />
      </Link>
    </div>
  )
}
