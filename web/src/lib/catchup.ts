// What a page missed while its live connection was down (internal plan §3.6, after LocalMotion's catch-up.ts): once it is
// back, one notice says what ended meanwhile.  The drop is on this browser's clock and the request log on the server's,
// so the drop is put on the server's clock first, with 5 s of slack before it.

import type { SwitchState } from './types'

export interface MissedRow {
  route_class?: string | null
  status?: number | null
  outcome?: string | null
  output_tokens?: number | null
  ended_at?: number | null
}

/** The notice, or null when nothing worth saying ended (pure, for tests). */
export function catchUpWords(rows: MissedRow[], sw: SwitchState | null | undefined, since: number): string | null {
  const gen = rows.filter((r) => r.route_class === 'inference' && (r.ended_at ?? 0) >= since)
  const answered = gen.filter((r) => (r.status ?? 500) < 400 && (r.outcome ?? 'ok') === 'ok' && (r.output_tokens ?? 0) > 0).length
  const failed = gen.filter((r) => (r.status ?? 0) >= 400 || (r.outcome && r.outcome !== 'ok')).length
  const parts: string[] = []
  if (answered) parts.push(`${answered} ${answered === 1 ? 'answer' : 'answers'}`)
  if (failed) parts.push(`${failed} ${failed === 1 ? 'request' : 'requests'} that did not finish`)
  const ended = sw && sw.ended_at && sw.ended_at >= since ? sw : null
  if (ended) parts.push(ended.status === 'done' ? `the switch to ${ended.to} finished` : `the switch to ${ended.to} did not finish`)
  if (!parts.length) return null
  const list = parts.length > 1 ? `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}` : parts[0]
  return `While the connection was down: ${list}.`
}
