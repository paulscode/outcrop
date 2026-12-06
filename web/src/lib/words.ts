// Live words (internal plan §3.1): the newest thinking and answer of a request as it is written, from the console's
// `words` topic.  Only the console's own chat and playground, and tokens whose owner chose to show their words live, ever
// send any; an app's request without that shows only its name.  Nothing here is stored: the topic is listened to only
// while a view shows it, and the last answer's words stay 10 minutes (the server drops them after that).

import { useEffect } from 'react'
import { live } from './live'
import { createStore, useStore } from './store'

export interface ToolWords {
  name: string
  chars: number
  args?: string
}

export interface Words {
  rid: string
  thinking: string
  answer: string
  tool: ToolWords | null
  at?: number
  ended_at?: number
  app?: string | null
}

export interface WordsState {
  live: Record<string, Words>
  last: Words | null
}

export const wordsStore = createStore<WordsState>({ live: {}, last: null })

/** Apply one message of the `words` topic (pure, for tests). */
export function reduceWords(s: WordsState, t: string, d: unknown): WordsState {
  if (t === 'words.snapshot') {
    const snap = (d ?? {}) as { live?: Words[]; last?: Words | null }
    return { live: Object.fromEntries((snap.live ?? []).map((w) => [w.rid, w])), last: snap.last ?? null }
  }
  if (t !== 'words' || !d || typeof d !== 'object') return s
  const m = d as Partial<Words> & { gone?: boolean; ended?: boolean }
  if (!m.rid) return s
  if (m.gone) {
    const { [m.rid]: _gone, ...rest } = s.live
    return { live: rest, last: s.last?.rid === m.rid ? null : s.last }
  }
  if (m.ended) {
    const w = s.live[m.rid]
    const { [m.rid]: _done, ...rest } = s.live
    return { live: rest, last: w && (w.answer || w.thinking) ? { ...w, ended_at: m.ended_at } : s.last }
  }
  return { ...s, live: { ...s.live, [m.rid]: { rid: m.rid, thinking: m.thinking ?? '', answer: m.answer ?? '', tool: m.tool ?? null, at: m.at } } }
}

let listeners = 0
let off: (() => void) | null = null

/** Listen to the `words` topic while mounted (every view that shows words shares one subscription); the words as they
 *  are now.  When the last view stops, the page keeps none of them either. */
export function useWords(enabled = true): WordsState {
  useEffect(() => {
    if (!enabled) return
    if (listeners++ === 0) off = live.on('words', (m) => wordsStore.set((s) => reduceWords(s, m.t, m.d)))
    return () => {
      if (--listeners === 0) {
        off?.()
        off = null
        wordsStore.set({ live: {}, last: null })
      }
    }
  }, [enabled])
  return useStore(wordsStore)
}

/** A tool call in plain words: Outcrop's own web tools by what they do, an app's by its name (it can't be put in words). */
export function toolWords(t: ToolWords | null | undefined): string | null {
  if (!t) return null
  const arg = (key: string) => {
    const m = new RegExp(`"${key}"\\s*:\\s*"((?:[^"\\\\]|\\\\.)*)`).exec(t.args ?? '')
    return m ? m[1].replace(/\\(.)/g, '$1') : null
  }
  const name = t.name.replace(/^mcp__web__/, '')
  if (name === 'web_search') {
    const q = arg('query') ?? arg('q')
    return q ? `Searching the web for “${q.length > 80 ? `${q.slice(0, 79)}…` : q}”` : 'Searching the web…'
  }
  if (name === 'open_page') {
    const u = arg('url')
    let host = ''
    try {
      host = u ? new URL(u).host : ''
    } catch {
      host = ''
    }
    return host ? `Reading a page: ${host}` : 'Reading a page…'
  }
  return t.name ? `Calling ${t.name}` : 'Getting a tool ready…'
}

/** The newest of a text, as much as fits a box: from the start of a word. */
export function tail(s: string, n: number): string {
  if (s.length <= n) return s
  const cut = s.slice(s.length - n)
  const sp = cut.indexOf(' ')
  return '…' + (sp >= 0 && sp < 30 ? cut.slice(sp + 1) : cut)
}
