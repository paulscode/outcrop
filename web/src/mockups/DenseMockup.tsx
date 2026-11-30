// A design mock-up of the Overview for a dense model on two cards (Qwen3.8-27B Q8_0, llama.cpp's tensor split, MTP
// drafts), replaying a recording made on a test server (dense-recording.json): both cards sampled every 250 ms, and the
// arrival of every token of two answers (code, then a story), whose bursts are the engine's verify steps.  Development
// build only (router.tsx).  The cards that stay as they are on the real Overview are drawn as outlines.

import { Gauge, History, ListOrdered, Sparkles } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { ContextDepth, at, type StripLayer } from '@/components/overview/ContextDepth'
import { DraftLane } from '@/components/overview/DraftLane'
import { TwinCards, type CardNow, type Step } from '@/components/overview/TwinCards'
import { Badge, Panel, PanelHeader } from '@/components/ui/misc'
import { Sparkline, Ticker } from '@/components/viz/basic'
import { toneText, toneVar } from '@/lib/engine'
import { fixed, int, pct } from '@/lib/format'
import { cn, useReducedMotion } from '@/lib/utils'
import rec from './dense-recording.json'

type Sample = [number, number, number, number, number, number, number] // t, util, mem used, mem total, temp, W, MHz
type RecStep = [number, number, string] // t (from the answer's start), tokens, text

const LOOP = 42 // seconds: the code answer, a pause, the story, a moment idle
const DEPTH0 = 14_200 // the conversation the mock-up pretends to be in: a document already read

interface Answer {
  name: string
  start: number
  steps: Step[]
  tokS: number
  kept: number
  drafted: number
}

const answers: Answer[] = Object.entries(rec.answers as unknown as Record<string, { start: number; steps: RecStep[]; tok_s: number; kept: number; drafted: number }>).map(
  ([name, a]) => ({ name, start: a.start, steps: a.steps.map(([t, n]) => ({ t: a.start + t, n })), tokS: a.tok_s, kept: a.kept, drafted: a.drafted }),
)
const cardSamples = rec.cards.map((c) => c.samples as unknown as Sample[])

function useLoopNow(): number {
  const reduced = useReducedMotion()
  const [now, setNow] = useState(0)
  useEffect(() => {
    const t0 = performance.now()
    let raf = 0
    let last = 0
    const tick = (t: number) => {
      if (t - last > (reduced ? 1000 : 33)) {
        last = t
        setNow((((t - t0) / 1000) % LOOP) - 0.5)
      }
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [reduced])
  return now
}

function cardAt(samples: Sample[], now: number, name: string): CardNow {
  let i = samples.findIndex((s) => s[0] > now)
  if (i === -1) i = samples.length
  const s = samples[Math.max(0, i - 1)]
  return {
    name,
    util: s[1],
    memUsedMib: s[2],
    memTotalMib: s[3],
    temp: s[4],
    power: s[5],
    smMhz: s[6],
    utilHistory: samples.slice(Math.max(0, i - 120), i).map((x) => x[1]),
  }
}

function Placeholder({ title, icon, note, className }: { title: string; icon: React.ReactNode; note: string; className?: string }) {
  return (
    <Panel className={cn('h-full border-dashed opacity-70', className)}>
      <PanelHeader icon={icon} title={title} meta="as on today's Overview" />
      <p className="p-4 text-[13px] text-muted">{note}</p>
    </Panel>
  )
}

export default function DenseMockup() {
  const now = useLoopNow()
  const active = answers.find((a) => a.steps.length && now >= a.start && now <= a.steps[a.steps.length - 1].t + 0.3) ?? null
  const done = useMemo(() => answers.flatMap((a) => a.steps).filter((s) => s.t <= now), [now])
  const stepsNow = active ? active.steps.filter((s) => s.t <= now) : []
  const tokens = stepsNow.reduce((a, s) => a + s.n, 0)
  const recent = done.filter((s) => now - s.t < 1.5)
  const rate = active ? recent.reduce((a, s) => a + s.n, 0) / 1.5 : null
  const last = [...answers].reverse().find((a) => a.steps.length && a.steps[a.steps.length - 1].t < now) ?? null
  const writtenBefore = answers.filter((a) => a.steps.length && a.steps[a.steps.length - 1].t < now).reduce((x, a) => x + a.steps.reduce((y, s) => y + s.n, 0), 0)
  const depth = DEPTH0 + writtenBefore + tokens
  // the hero's sparkline: tokens a second, one point every 0.5 s, the last 40 s
  const spark = useMemo(() => {
    const pts: number[] = []
    for (let t = now - 40; t <= now; t += 0.5) pts.push(done.filter((s) => s.t > t - 1.5 && s.t <= t).reduce((a, s) => a + s.n, 0) / 1.5)
    return pts
  }, [now, done])
  const cards = [cardAt(cardSamples[0], now, rec.cards[0].name), cardAt(cardSamples[1], now, rec.cards[1].name)] as [CardNow, CardNow]
  const tone = active ? 'answer' : 'neutral'

  // per card (the weights and the attention cache are split in two): estimated from the recorded VRAM use
  const strip = (title: string): { title: string; total: number; layers: StripLayer[] } => ({
    title,
    total: 24,
    layers: [
      { key: 'w', label: 'Weights', gib: 13.3, color: 'var(--layer-1)', note: 'Half of every layer of Qwen3.8-27B at Q8_0: both cards work on each token.' },
      { key: 'kv', label: 'Attention cache', gib: 5.2, color: 'var(--layer-5)', note: 'This card’s half of the cache for 262,144 tokens, set aside at start.' },
      { key: 'mtp', label: 'Draft layer', gib: 1.6, color: 'var(--layer-4)', note: 'The MTP layer that guesses the next three tokens.' },
      { key: 'buf', label: 'Buffers', gib: 1.8, color: 'var(--layer-7)', note: 'Working memory for the layers and the hand-over between the cards.' },
    ],
  })

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
      <div className="rounded-xl border border-info/30 bg-panel-2 px-4 py-2.5 text-[13px] text-muted lg:col-span-12">
        <span className="font-medium text-fg">Mock-up:</span> the Overview for a dense model on two cards, replaying a recording
        (two M6000s, Qwen3.8-27B Q8_0 with drafts: a code answer, then a story, every {LOOP} s). New: the draft lane in
        the hero, the twin cards and context depth.
      </div>

      {/* the hero, as today's, with the draft lane */}
      <section className="panel relative overflow-hidden lg:col-span-8" aria-label="Now">
        <div className="pointer-events-none absolute -right-24 -top-28 size-80 rounded-full opacity-[0.13] blur-3xl transition-colors duration-700" style={{ background: toneVar[tone] }} aria-hidden />
        <div className="relative p-5 sm:p-6">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <span className="relative inline-flex size-3" aria-hidden>
              <span className={cn('relative size-3 rounded-full', !active && 'animate-breathe')} style={{ background: toneVar[tone], boxShadow: `0 0 18px ${toneVar[tone]}` }} />
            </span>
            <h2 className={cn('text-xs font-semibold uppercase tracking-[0.14em]', toneText[tone])}>{active ? 'Answering' : 'Ready'}</h2>
            <div className="ml-auto flex items-center gap-1.5">
              <span className="text-[13px] font-medium">dense</span>
              <span className="num text-xs text-muted">Qwen3.8-27B Q8_0 · 262K · two cards</span>
            </div>
          </div>
          <div className="mt-4 grid items-end gap-5 sm:grid-cols-[1fr_auto]">
            <div className="min-w-0">
              <div className="num text-[44px] font-light leading-none tracking-tight sm:text-[56px]">
                {active ? (
                  <>
                    <Ticker value={rate} format={(v) => fixed(v, 1)} className="text-answer" />
                    <span className="ml-2 text-lg font-normal text-muted">tok/s</span>
                  </>
                ) : last ? (
                  <>
                    <span className="text-fg">{fixed(last.tokS, 1)}</span>
                    <span className="ml-2 text-lg font-normal text-muted">tok/s</span>
                  </>
                ) : (
                  <span className="text-muted">Ready</span>
                )}
              </div>
              <p className="num mt-2.5 min-h-5 text-[13px] text-muted">
                {active ? `${int(tokens)} tokens · ${active.name === 'code' ? 'a Python class' : 'a short story'}` : last ? `the last answer · ready for requests` : 'Ready for requests'}
              </p>
            </div>
            <div className="hidden sm:block">
              <div className="relative h-16 w-[260px] border-b border-line">
                <Sparkline values={spark} width={260} height={64} max={45} color="var(--answer)" className="absolute inset-0" />
              </div>
              <div className="mt-1 flex justify-between text-[10px] text-muted">
                <span>40 s</span>
                <span>tok/s</span>
                <span>now</span>
              </div>
            </div>
          </div>
          <div className="mt-5 border-t border-line pt-4">
            <div className="mb-1.5 text-[11px] font-medium uppercase tracking-wider text-faint">Draft lane</div>
            <DraftLane
              steps={active ? stepsNow : last ? last.steps : []}
              draftMax={rec.model.draft_max}
              kept={(active ?? last)?.kept}
              drafted={(active ?? last)?.drafted}
            />
          </div>
        </div>
      </section>

      <div className="lg:col-span-4">
        <TwinCards cards={cards} steps={done} now={now} draftMax={rec.model.draft_max} model="Qwen3.8-27B Q8_0" />
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:col-span-12 lg:grid-cols-12">
        <div className="lg:col-span-4">
          <Placeholder title="Today" icon={<Sparkles />} note="Requests, tokens and apps today: the same for every engine." />
        </div>
        <div className="lg:col-span-3">
          <Placeholder title="Queue" icon={<ListOrdered />} note="Who is waiting: one conversation at a time with drafts on." />
        </div>
        <div className="sm:col-span-2 lg:col-span-5">
          <Panel className="h-full">
            <PanelHeader icon={<History />} title="Prompt reuse" meta="replaces the conversation cache" />
            <div className="grid gap-1 p-4 text-[13px]">
              <div className="num text-[28px] font-light leading-none">
                {pct(DEPTH0 / (DEPTH0 + 120))}
              </div>
              <p className="text-muted">
                of the last prompt came from the engine’s own cache ({int(DEPTH0)} of {int(DEPTH0 + 120)} tokens): only
                the new question was read. llama.cpp keeps one conversation per slot.
              </p>
            </div>
          </Panel>
        </div>
      </div>

      <div className="lg:col-span-8">
        <ContextDepth
          max={rec.model.context}
          depth={depth}
          decode={rec.depth.decode as Array<[number, number]>}
          decodeDrafts={rec.depth.decode_drafts as Array<[number, number]>}
          prompt={rec.depth.prompt as Array<[number, number]>}
          drafts
          cards={[strip('GPU A'), strip('GPU B')]}
          ram={{ total: rec.ram.total_gib, used: rec.ram.engine_gib, label: 'The engine', note: 'Everything else the model needs is on the cards: the RAM is free for other services.' }}
        />
      </div>
      <div className="lg:col-span-4">
        <Placeholder title="Recent" icon={<History />} note="Alerts and events: the same for every engine." />
      </div>

      <Panel className="lg:col-span-12">
        <PanelHeader icon={<Gauge />} title="Insights" meta="for a dense model" />
        <div className="grid gap-3 p-4 sm:grid-cols-3">
          {answers.map((a) => (
            <div key={a.name} className="rounded-lg border border-line bg-panel-2 p-3">
              <div className="text-[11px] font-medium uppercase tracking-wider text-faint">Drafts kept · {a.name}</div>
              <div className="num mt-1 text-[22px] font-light">{pct(a.kept / a.drafted)}</div>
              <p className="mt-1 text-[12px] text-muted">
                {a.kept} of {a.drafted} guessed tokens were right: {fixed(a.tokS, 1)} tok/s, against 12.6 without drafts.
              </p>
            </div>
          ))}
          <div className="rounded-lg border border-line bg-panel-2 p-3">
            <div className="text-[11px] font-medium uppercase tracking-wider text-faint">Cost of depth</div>
            <div className="num mt-1 text-[22px] font-light">−{pct(1 - at(rec.depth.decode_drafts as Array<[number, number]>, 47559) / at(rec.depth.decode_drafts as Array<[number, number]>, 0))}</div>
            <p className="mt-1 text-[12px] text-muted">answers at 48K tokens deep, against an empty context (measured).</p>
          </div>
        </div>
        <div className="flex flex-wrap gap-2 border-t border-line px-4 py-2.5">
          <Badge>no experts: the experts-in-VRAM insight is left out</Badge>
          <Badge>one conversation at a time with drafts (four at once: 32.8 tok/s together, drafts off)</Badge>
        </div>
      </Panel>
    </div>
  )
}
