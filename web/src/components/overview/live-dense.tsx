// The Overview's views for a llama.cpp model (the dense model on two cards, Qwen4 on one), fed live: the verify steps come with each 1 s sample (from
// lib/llama_adapter.py through the console), the cards from NVML, the depth curves from the running preset's measurements.
// The components themselves (TwinCards, DraftLane, ContextDepth) are drawn from plain props; this file wires them up.

import { History } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { int, isNum, pct, packLabel } from '@/lib/format'
import { clockOffset } from '@/lib/clock'
import { engineStore, metricsStore, switchStore } from '@/lib/live'
import { usePresets, useServerState } from '@/lib/queries'
import { useStore } from '@/lib/store'
import type { MetricsSample } from '@/lib/types'
import { useReducedMotion } from '@/lib/utils'
import { Empty, Panel, PanelHeader } from '../ui/misc'
import { ContextDepth, type StripLayer } from './ContextDepth'
import { DraftLane } from './DraftLane'
import { TwinCards, type CardNow, type Step } from './TwinCards'

/** A switch is under way: the engine's last snapshot is the old engine's until the new one answers (for Flash-Next,
 *  minutes), so it does not say what runs. */
function useSwitching(): boolean {
  return useStore(switchStore, (sw) => !!sw && (sw.status === 'running' || sw.status === 'waiting'))
}

/** The preset the engine names itself (a dense model's adapter does), unless a switch is under way. */
export function useOwnPreset(): string | null {
  const switching = useSwitching()
  const own = useStore(engineStore, (e) => e?.engine?.preset ?? null)
  return switching ? null : own
}

/** The preset the engine runs: the dense adapter says it itself; otherwise the console's own record. */
function useRunningPreset() {
  const { data: presets } = usePresets()
  const { data: st } = useServerState()
  const name = useOwnPreset() ?? st?.server.preset
  return presets?.presets.find((p) => p.name === name)
}

/** The engine that runs now is a dense model (llama.cpp behind the adapter), and no switch is under way. */
export function useDense(): boolean {
  const switching = useSwitching()
  return useStore(engineStore, (e) => e?.engine?.shape === 'dense') && !switching
}

export { clockOffset } from '@/lib/clock'

/** Every verify step of the last five minutes, from the 1 s samples, on the browser's clock (the steps carry the
 *  server's, and the replay compares them with Date.now()). */
export function useStepLog(): Step[] {
  const history = useStore(metricsStore, (m) => m.history)
  const offset = useRef<number | null>(null)
  return useMemo(() => {
    const newest = history[history.length - 1]
    if (newest) offset.current = clockOffset(offset.current, newest.t, Date.now() / 1000)
    const off = offset.current ?? 0
    const out: Step[] = []
    for (const s of history) for (const [t, n] of s.engine?.steps ?? []) out.push({ t: t + off, n })
    return out
  }, [history])
}

/** The steps of the answer being written, or of the last one: the run back from the newest step with no gap over 3 s. */
export function currentRun(steps: Step[]): Step[] {
  let i = steps.length - 1
  while (i > 0 && steps[i].t - steps[i - 1].t < 3) i--
  return steps.slice(Math.max(0, i))
}

/** The time, a little behind the clock: steps arrive a second at a time, and are replayed at the pace they happened. */
function useReplayNow(delay = 1.2): number {
  const reduced = useReducedMotion()
  const [now, setNow] = useState(() => Date.now() / 1000 - delay)
  useEffect(() => {
    if (reduced) {
      const id = setInterval(() => setNow(Date.now() / 1000 - delay), 1000)
      return () => clearInterval(id)
    }
    let raf = 0
    let last = 0
    const tick = (t: number) => {
      if (t - last > 33) {
        last = t
        setNow(Date.now() / 1000 - delay)
      }
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [reduced, delay])
  return now
}

export function LiveDraftLane() {
  const steps = useStepLog()
  const run = useMemo(() => currentRun(steps), [steps])
  const draftMax = useStore(engineStore, (e) => e?.engine?.draft_max ?? 3)
  const last = useStore(engineStore, (e) => [...(e?.requests ?? [])].reverse().find((r) => isNum(r.drafts_offered)) ?? null)
  if (!draftMax) return null
  return <DraftLane steps={run} draftMax={draftMax} kept={last?.drafts_accepted} drafted={last?.drafts_offered} />
}

/** Two cards, as the twin view wants them: each card's latest figures and its load over the last minute. */
function useCards(): [CardNow, CardNow] | null {
  const history = useStore(metricsStore, (m) => m.history)
  const name = useStore(engineStore, (e) => e?.hardware_static?.gpu_name ?? 'GPU')
  return useMemo(() => {
    const last: MetricsSample | undefined = history[history.length - 1]
    const cards = last?.gpu?.cards
    if (!cards || cards.length < 2) return null
    const recent = history.slice(-120)
    return [0, 1].map((i) => {
      const c = cards[i]
      return {
        name: String(name),
        util: c.util ?? null,
        memUsedMib: c.mem_used ?? null,
        memTotalMib: c.mem_total ?? null,
        temp: c.temp ?? null,
        power: c.power ?? null,
        smMhz: null,
        utilHistory: recent.map((s) => s.gpu?.cards?.[i]?.util ?? null),
      }
    }) as [CardNow, CardNow]
  }, [history, name])
}

/** Twin cards for any two-card profile: with a dense model the link pulses its verify steps; with Flash-Next's layer
 *  split it shows the split. */
export function LiveTwinCards({ fallback }: { fallback: React.ReactNode }) {
  const cards = useCards()
  const dense = useDense()
  const steps = useStepLog()
  const now = useReplayNow()
  const draftMax = useStore(engineStore, (e) => e?.engine?.draft_max ?? 0)
  const preset = useRunningPreset()
  if (!cards) return <>{fallback}</>
  const model = dense ? `${preset?.name ?? 'dense'} · ${preset ? packLabel(preset) : ''}` : (preset?.name ?? 'layer split')
  // a llama.cpp model on one of the two cards (Qwen4): the other is free, and no step crosses the link
  const oneCard = dense && preset?.gpus === 1
  const byLayer = dense && preset?.split === 'layer'
  return (
    <TwinCards
      cards={cards}
      steps={dense && !oneCard ? steps : null}
      now={now}
      draftMax={draftMax || 3}
      model={model}
      oneCard={oneCard}
      footer={oneCard ? 'the whole model on GPU A; GPU B is free' : dense && !byLayer ? 'every token goes through every layer on both cards' : 'half the layers on each card, every token through both in turn'}
    />
  )
}

export function LiveContextDepth() {
  const preset = useRunningPreset()
  const used = useStore(engineStore, (e) => e?.engine?.context_used ?? 0)
  const drafts = useStore(engineStore, (e) => (e?.engine?.draft_max ?? 0) > 0)
  const generated = useStore(metricsStore, (m) => (m.latest?.engine?.state === 'answering' || m.latest?.engine?.state === 'thinking' ? m.latest?.engine?.generated ?? 0 : 0))
  const cards = useStore(metricsStore, (m) => m.latest?.gpu?.cards ?? null)
  const host = useStore(metricsStore, (m) => m.latest?.host ?? null)
  const depth = preset?.depth
  if (!preset || !depth) return <Panel className="h-full"><Empty title="No measurements for this preset" /></Panel>
  const v = depth.vram_per_card
  const slots = Math.max(1, preset.slots ?? 1)
  // the cards the model runs on: both for the dense model's tensor split, the first alone for Qwen4
  const usedCards = Math.min(2, preset.gpus ?? 2)
  const split = usedCards > 1 && (cards?.length ?? 0) > 1
  const byLayer = preset.split === 'layer'
  const strips = (cards ?? []).slice(0, usedCards).map((c, i) => {
    const total = (c.mem_total ?? 24576) / 1024
    const usedGib = (c.mem_used ?? 0) / 1024
    const layers: StripLayer[] = v
      ? [
          { key: 'w', label: 'Weights', gib: v.weights, color: 'var(--layer-1)', note: split ? (byLayer ? 'Half the layers: the cards take turns on each token.' : 'Half of every layer: both cards work on each token.') : 'Every layer: this card does all the work.' },
          { key: 'kv', label: 'Attention cache', gib: (v.cache_per_mtoken * preset.context * slots) / 1_048_576, color: 'var(--layer-5)', note: `${split ? (byLayer ? 'The cache of this card’s layers' : 'This card’s half of the cache') : 'The cache'} for ${slots > 1 ? `${slots} conversations of ` : ''}${int(preset.context)} tokens, set aside when the model loads.` },
          { key: 'mtp', label: 'Draft layer', gib: drafts ? v.drafts : 0, color: 'var(--layer-4)', note: 'The MTP layer that guesses the next tokens.' },
        ]
      : []
    const named = layers.reduce((a, l) => a + l.gib, 0)
    if (usedGib > named) layers.push({ key: 'buf', label: 'Buffers', gib: usedGib - named, color: 'var(--layer-7)', note: split ? 'Working memory for the layers and the hand-over between the cards (measured: what the card uses beyond the rest).' : 'Working memory for the layers (measured: what the card uses beyond the rest).' })
    return { title: `GPU ${i ? 'B' : 'A'}`, total, layers }
  })
  return (
    <ContextDepth
      max={preset.context}
      depth={used + generated}
      decode={depth.decode}
      decodeDrafts={drafts && depth.decode_drafts?.length ? depth.decode_drafts : depth.decode}
      prompt={depth.prompt}
      drafts={drafts && !!depth.decode_drafts?.length}
      cards={strips}
      ram={{ total: host?.ram_total ?? 1, used: host?.ram_used ?? 0, label: 'In use on this server', note: 'Everything the server runs: the model itself lives on the cards and needs little RAM (Qwen4’s engram is read from the disk as it goes, through the page cache).' }}
    />
  )
}

/** For a dense model, instead of Strata's conversation cache: how much of the last prompt llama.cpp kept from before. */
export function PromptReuseCard() {
  const last = useStore(engineStore, (e) => [...(e?.requests ?? [])].reverse().find((r) => isNum(r.prompt_tokens)) ?? null)
  const share = last && last.prompt_tokens ? (last.reused ?? 0) / last.prompt_tokens : null
  return (
    <Panel className="h-full">
      <PanelHeader icon={<History />} title="Prompt reuse" meta="what the engine kept from the conversation" />
      {last && share !== null ? (
        <div className="grid gap-1 p-4 text-[13px]">
          <div className="num text-[28px] font-light leading-none">{pct(share)}</div>
          <p className="text-muted">
            of the last prompt was already in the engine (<span className="num">{int(last.reused ?? 0)}</span> of{' '}
            <span className="num">{int(last.prompt_tokens)}</span> tokens): only the rest was read. llama.cpp keeps the
            conversation of each slot.
          </p>
        </div>
      ) : (
        <Empty title="No answers yet" />
      )}
    </Panel>
  )
}
