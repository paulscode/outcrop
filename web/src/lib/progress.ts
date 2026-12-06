// Prompt-reading progress (prefill) for the request the engine is on: how far, how fast, how long is left.
// From the 1 s samples (engine.prompt_read / prompt_total) when the engine reports them; otherwise an estimate from the
// prompt's size, the time spent and the preset's measured reading speed, clearly marked as one.

import { useMemo } from 'react'
import { useServerOffset } from './clock'
import { useSteadyLeft } from './steady'
import { isNum } from './format'
import { engineStore, metricsStore, riverStore } from './live'
import { usePresets } from './queries'
import { useStore } from './store'
import { useNow } from './utils'
import { activeRid, isGenerating, type RiverState } from './requests'
import type { Flight, MetricsSample } from './types'

export interface Prefill {
  reading: boolean
  read: number | null
  total: number | null
  fraction: number | null
  speed: number | null
  left: number | null
  elapsed: number | null
  estimated: boolean
  /** the engine's chunk (its prefill cap): it says how far it has read once per chunk */
  cap: number
  /** how far the engine itself last said it had read (null before its first chunk ends) */
  reported: number | null
}

export const CHUNK = 8192
const NONE: Prefill = { reading: false, read: null, total: null, fraction: null, speed: null, left: null, elapsed: null, estimated: false,
  cap: CHUNK, reported: null }

export interface PrefillOptions {
  /** the engine's chunk size (engine.prefill_cap) */
  cap?: number | null
  /** when the engine took the prompt, on the server's clock (readingStart) */
  start?: number | null
  /** the server's time now; the newest sample's by default */
  now?: number
}

/** Prefill progress from the recent samples (pure, for tests).
 *
 *  The engine says how far it has read once per chunk (8,192 tokens), and nothing before its first chunk ends.  So:
 *  the speed is taken from its last two reports, however far apart (the times each was first seen); between reports
 *  the position moves on at that speed, marked as an estimate, never past the end of the chunk being read; before the
 *  first report, from the time spent at the measured speed, never past the first chunk.  `measuredSpeed`: what this
 *  server has learned of the preset (its preset card's reading_tok_s), standing in until two reports give one. */
export function prefillFrom(
  history: MetricsSample[],
  live: { prompt_tokens?: number | null; elapsed_s?: number | null; state?: string } | null | undefined,
  measuredSpeed: number | null,
  opts: PrefillOptions = {},
): Prefill {
  const last = history[history.length - 1]
  const st = (last?.engine?.state || '').toLowerCase()
  if (!last || !(st === 'reading' || st === 'prefill')) return NONE
  const cap = opts.cap && opts.cap > 0 ? opts.cap : CHUNK
  const now = opts.now ?? last.t
  const total = last.engine.prompt_total ?? live?.prompt_tokens ?? null
  // the run of reading samples: when it began, and each new position the engine reported in it (first seen)
  let runStart = last.t
  const reports: Array<{ t: number; read: number }> = []
  for (let i = history.length - 1; i >= 0; i--) {
    const e = history[i].engine
    const s2 = (e?.state || '').toLowerCase()
    if (s2 !== 'reading' && s2 !== 'prefill') break
    runStart = history[i].t
    if (isNum(e.prompt_read) && e.prompt_read > 0 && (!isNum(total) || !isNum(e.prompt_total) || e.prompt_total === total)) {
      if (reports.length && reports[0].read === e.prompt_read) reports[0].t = history[i].t   // first seen earlier
      else if (!reports.length || e.prompt_read < reports[0].read) reports.unshift({ t: history[i].t, read: e.prompt_read })
    }
  }
  const start = isNum(opts.start) ? Math.min(opts.start, runStart) : runStart
  const elapsed = Math.max(now - start, live?.elapsed_s ?? 0) || null
  let speed: number | null = null
  if (reports.length >= 2) {
    const [a, b] = reports.slice(-2)
    if (b.t > a.t && b.read > a.read) speed = (b.read - a.read) / (b.t - a.t)
  }
  speed = speed ?? measuredSpeed
  const lastReport = reports.length ? reports[reports.length - 1] : null
  if (lastReport && isNum(total) && total > 0) {
    const r = lastReport.read
    const boundary = Math.min(total, (Math.floor(r / cap) + 1) * cap)
    const moved = speed ? Math.min(boundary - 1, r + speed * Math.max(0, now - lastReport.t)) : r
    const read = Math.max(r, Math.min(total, moved))
    return {
      reading: true, read, total, fraction: Math.min(1, read / total), speed,
      left: speed ? Math.max(0, (total - read) / speed) : null, elapsed,
      estimated: read > r + 1, cap, reported: r,
    }
  }
  // no report yet: from the time spent at the measured speed, within the first chunk
  if (isNum(total) && total > 0 && isNum(elapsed) && speed) {
    const est = Math.min(Math.min(cap, total) * 0.99, elapsed * speed)
    return {
      reading: true, read: est, total, fraction: est / total, speed,
      left: Math.max(0, (total - est) / speed), elapsed, estimated: true, cap, reported: null,
    }
  }
  return { ...NONE, reading: true, total: isNum(total) ? total : null, elapsed, cap }
}

/** The running preset's reading speed as this server knows it (its preset card: learned from its own requests, else
 *  the profile's measured figure, else an Ubuntu install's benchmark). */
export function useMeasuredPrefill(): number | null {
  const { data } = usePresets()
  const cur = data?.presets.find((p) => p.running)
  // the running preset's; while none is known to run (a switch, a fake engine's own preset), the profile's figure,
  // which every preset of it shares
  const any = data?.presets.find((p) => p.reading_from === 'profile' && p.reading_tok_s)
  return cur?.reading_tok_s ?? cur?.measured?.doc4k?.prompt ?? any?.reading_tok_s ?? null
}

export function usePrefill(): Prefill {
  const history = useStore(metricsStore, (s) => s.history)
  const live = useStore(engineStore, (e) => e?.live ?? null)
  const cap = useStore(engineStore, (e) => e?.engine?.prefill_cap ?? null)
  const river = useStore(riverStore)
  const measured = useMeasuredPrefill()
  const offset = useServerOffset()
  const now = useNow(1000)
  const rid = activeRid(river)
  const f = rid ? river.inflight[rid] : null
  const start = f && !f.first_token_at ? readingStart(f, river) : null
  const p = useMemo(() => prefillFrom(history, live, measured, { cap, start, now: now - offset }),
    [history, live, measured, cap, start, now, offset])
  // the time left counts down steadily for one prompt (lib/steady.ts): never back up by a second or two
  const left = useSteadyLeft(p.reading && isNum(p.total) ? `prompt:${p.total}` : null, p.left)
  return left === p.left ? p : { ...p, left }
}

/** When the engine began reading flight f's prompt, on the server's clock: when the gateway passed it on (its arrival
 *  plus any hold), or, if a request that came before it was still being answered then, when that one ended (the engine
 *  takes one at a time).  Known as soon as the request is, unlike the engine's own elapsed time, which comes with
 *  /metrics every few seconds and would make a count of seconds stall and jump. */
export function readingStart(f: Flight, s: RiverState): number {
  let start = f.started_at + (f.held_ms ?? 0) / 1000
  for (const r of s.recent) {
    if (isGenerating(r) && r.started_at < f.started_at && r.ended_at && r.ended_at > start) start = r.ended_at
  }
  return start
}

export interface Receipt {
  /** tokens read now, and in how long */
  read: number
  secs: number | null
  /** tokens that came from the conversation cache, and about how long reading them would have taken */
  reused: number
  saved: number | null
  total: number
}

/** What reading a finished request's prompt took, from its record (the engine's own figures, matched when it ended):
 *  how much was read and how fast, how much came from memory and about how long that saved at `speed` (this server's
 *  reading speed).  Null without the figures. */
export function receiptOf(f: Flight | null | undefined, speed: number | null): Receipt | null {
  if (!f || !isNum(f.prompt_tokens) || f.prompt_tokens <= 0) return null
  const reused = isNum(f.reused_tokens) ? Math.min(f.reused_tokens, f.prompt_tokens) : 0
  const read = f.prompt_tokens - reused
  const secs = isNum(f.prefill_tok_s) && f.prefill_tok_s > 0 ? read / f.prefill_tok_s : null
  const rate = speed ?? (isNum(f.prefill_tok_s) && f.prefill_tok_s > 0 ? f.prefill_tok_s : null)
  return { read, secs, reused, saved: reused > 0 && rate ? reused / rate : null, total: f.prompt_tokens }
}
