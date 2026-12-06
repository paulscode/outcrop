// What the server is doing now, as one figure that every place shows the same way: the hero, the header's pill and its
// peek, and the tab's title (after LocalMotion's figures.ts).  A time left that counts down never climbs back up by a
// second or two when the estimate wobbles; the connection lost is said, and the figures with it are not shown as live.

import { useEffect, useRef, useState } from 'react'
export { steadyLeft, useSteadyLeft, type Shown } from './steady'
import { engineWords, type Meaning } from './engine'
import { fixed, secs } from './format'
import { metricsStore, riverStore, switchStore, useConnStatus } from './live'
import { useSecondsSince } from './clock'
import { readingStart, usePrefill, type Prefill } from './progress'
import { activeRid, inflightList, isGenerating } from './requests'
import { useStore } from './store'
import { switchProgress } from './switching'
import { useNow } from './utils'

// ---------------------------------------------------------------------------------------------- the connection
/** The live connection has been down long enough to say so (the "paused" notice's 2.5 s), and when the server was last
 *  heard from (this browser's clock). */
export function useLost(): { lost: boolean; since: number | null } {
  const st = useConnStatus()
  const [lost, setLost] = useState(false)
  const heard = useRef<number | null>(null)
  const latest = useStore(metricsStore, (m) => m.latest)
  useEffect(() => {
    if (latest) heard.current = Date.now() / 1000
  }, [latest])
  useEffect(() => {
    if (st === 'open' || st === 'idle') {
      setLost(false)
      return
    }
    const id = setTimeout(() => setLost(true), 2500)
    return () => clearTimeout(id)
  }, [st])
  return { lost, since: lost ? heard.current : null }
}

// ---------------------------------------------------------------------------------------------- the figure now
export interface NowFigure {
  key: string
  tone: Meaning
  /** what it is doing, in words: "Reading the prompt", "Answering", "Switching to balanced" */
  label: string
  /** its one figure, short: "41%", "46 tok/s", "12 s"; null when there is none */
  figure: string | null
  /** progress with a known end (a prompt read, a switch), for a ring; null otherwise */
  fraction: number | null
  running: number
  waiting: number
  lost: boolean
  prefill: Prefill
}

/** The figure for the state now (pure, for tests). */
export function nowFigure(args: {
  words: { key: string; label: string; tone: Meaning }
  prefill: Prefill
  tokS: number | null | undefined
  switching: { to: string; fraction: number } | null
  readSecs: number | null
  running: number
  waiting: number
  lost: boolean
}): NowFigure {
  const { words, prefill, tokS, switching, readSecs, running, waiting, lost } = args
  const base = { running, waiting, lost, prefill }
  if (lost) return { ...base, key: 'lost', tone: 'neutral', label: 'Connection lost', figure: null, fraction: null }
  if (switching) {
    return { ...base, key: 'switching', tone: 'warn', label: `Switching to ${switching.to}`, figure: `${Math.round(switching.fraction * 100)}%`,
      fraction: switching.fraction }
  }
  if (words.key === 'reading') {
    const f = prefill.fraction
    return { ...base, key: 'reading', tone: 'read', label: 'Reading the prompt',
      figure: f !== null ? `${prefill.estimated ? '~' : ''}${Math.round(f * 100)}%` : readSecs !== null ? secs(readSecs) : null,
      fraction: f }
  }
  if (words.key === 'thinking' || words.key === 'answering') {
    return { ...base, key: words.key, tone: words.tone, label: words.label, figure: tokS ? `${fixed(tokS, 0)} tok/s` : null, fraction: null }
  }
  return { ...base, key: words.key, tone: words.tone, label: words.label, figure: null, fraction: null }
}

/** Whole seconds the engine has been reading the active request's prompt, counted once a second from when it took
 *  it (lib/clock.ts, lib/progress.ts readingStart); null when no prompt is being read or the connection is lost. */
export function useReadSeconds(): number | null {
  const river = useStore(riverStore)
  const state = useStore(metricsStore, (m) => (m.latest?.engine?.state ?? '').toLowerCase())
  const { lost } = useLost()
  const rid = activeRid(river)
  const f = rid ? river.inflight[rid] : null
  const reading = state === 'reading' || state === 'prefill'
  return useSecondsSince(!lost && reading && f && !f.first_token_at ? readingStart(f, river) : null)
}

/** The figure now, for every place that shows it: the same seconds, percent and speed as the hero. */
export function useNowFigure(): NowFigure {
  const readSecs = useReadSeconds()
  const sample = useStore(metricsStore, (m) => m.latest)
  const sw = useStore(switchStore)
  const river = useStore(riverStore)
  const prefill = usePrefill()
  const { lost } = useLost()
  const now = useNow(1000)
  const switchingNow = !!sw && (sw.status === 'running' || sw.status === 'waiting')
  const words = engineWords(sample?.engine, switchingNow)
  const sp = switchingNow && sw ? switchProgress(sw, now) : null
  const rid = activeRid(river)
  const gen = inflightList(river).filter(isGenerating)
  return nowFigure({
    words,
    prefill,
    tokS: sample?.engine?.tok_s,
    switching: sp && sw ? { to: sw.to, fraction: sp.fraction } : null,
    readSecs,
    running: rid ? 1 : 0,
    waiting: Math.max(0, gen.length - (rid ? 1 : 0)),
    lost,
  })
}

// ----------------------------------------------------------------------------------------------- the tab's title
/** The tab's title from the figure: "Reading 41% · Outcrop", "Answering 46 tok/s · Outcrop", "Connection lost ·
 *  Outcrop"; just the name when idle.  Rounded figures, so it changes at most about once a second. */
export function titleFor(f: NowFigure, base = 'Outcrop'): string {
  if (f.key === 'lost') return `Connection lost · ${base}`
  if (f.key === 'switching' || f.key === 'reading' || f.key === 'thinking' || f.key === 'answering') {
    const word = f.key === 'switching' ? f.label : f.label.split(' ')[0]
    return `${word}${f.figure ? ` ${f.figure}` : ''} · ${base}`
  }
  return base
}

/** Keep the tab's title current.  A page's own title (Chat's "⏸ A page waits for your yes") takes precedence while it
 *  is set: the title is left alone while it starts with that mark. */
export function useTabTitle(f: NowFigure, base = 'Outcrop'): void {
  const want = titleFor(f, base)
  useEffect(() => {
    if (document.title.startsWith('⏸')) return
    if (document.title !== want) document.title = want
  }, [want])
  useEffect(() => () => {
    if (!document.title.startsWith('⏸')) document.title = base
  }, [base])
}

