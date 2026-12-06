// The answer taking shape, in the Overview's hero (internal plan §3.1, after LocalMotion's LlmSurface): the newest of its
// thinking (quiet, in italics) until the answer begins, then the answer with a caret, and the tool call being written in
// plain words.  Only the console's own chat and playground, and apps whose token shows its words live, send words; any
// other request shows only who sent it.  At rest, the last answer's final lines, dimmed, for 10 minutes (D2).  The box
// always keeps its height, so the hero never moves.  For screen readers, a line of what it is doing, not the stream.

import { Link } from '@tanstack/react-router'
import { dur, int } from '@/lib/format'
import type { Flight } from '@/lib/types'
import { cn } from '@/lib/utils'
import { tail, toolWords, type Words } from '@/lib/words'

const HEIGHT = 'h-[84px]'
const KEEP = 340

export function LiveWords({
  active,
  stateKey,
  words,
  last,
  now,
}: {
  /** the request the engine is on, if any */
  active: Flight | null
  /** what the engine is doing: reading, thinking, answering, idle ... */
  stateKey: string
  /** that request's words, when it sends them */
  words: Words | null
  /** the last answer's words, at rest */
  last: Words | null
  now: number
}) {
  const busy = !!active
  const restAge = last?.ended_at ? now - last.ended_at : null
  const resting = !busy && last && restAge !== null && restAge < 600
  const tool = words ? toolWords(words.tool) : null
  const answering = !!words?.answer
  let summary = ''
  let body: React.ReactNode
  // the streaming text is hidden from screen readers (a line of what it is doing stands in); the rest is read as it is
  let hidden = false
  if (busy && words && (words.answer || words.thinking || tool)) {
    summary = answering ? 'Writing the answer' : tool ? tool : 'Thinking'
    hidden = true
    body = (
      <p className="whitespace-pre-wrap break-words text-[12.5px] leading-snug">
        {answering ? (
          <span className="text-fg">
            {tail(words.answer, KEEP)}
            <span className="words-caret" />
          </span>
        ) : words.thinking ? (
          <span className="italic text-muted">{tail(words.thinking, KEEP)}</span>
        ) : null}
      </p>
    )
  } else if (busy && stateKey === 'reading') {
    summary = 'Reading the prompt'
    body = <span className="m-auto text-[11px] font-semibold uppercase tracking-[0.18em] text-read/80">Reading</span>
  } else if (busy) {
    summary = ''
    body = (
      <p className="m-auto max-w-sm text-center text-[12.5px] text-muted">
        A request from <span className="font-medium text-fg">{active.app ?? 'an app'}</span>.
        <span className="mt-0.5 block text-[11.5px] text-faint">
          Its words stay between the app and you.{' '}
          <Link to="/access" className="underline decoration-dotted hover:text-fg">
            Show an app’s words
          </Link>
        </span>
      </p>
    )
  } else if (resting && last) {
    summary = 'The last answer'
    hidden = true
    body = (
      <>
        <p className="whitespace-pre-wrap break-words text-[12.5px] leading-snug text-muted opacity-75">
          {tail(last.answer || last.thinking, KEEP)}
        </p>
        <p className="absolute right-2.5 top-1.5 rounded bg-panel px-1.5 text-[10.5px] text-faint">
          {last.app ? `${last.app} · ` : ''}answered <span className="num">{dur(restAge ?? 0)}</span> ago
        </p>
      </>
    )
  } else {
    summary = ''
    body = <span className="m-auto text-[11px] uppercase tracking-[0.18em] text-faint">Answers appear here as they are written</span>
  }
  return (
    <div className={cn('relative mt-4 flex overflow-hidden rounded-lg border border-line bg-panel-2/60 px-3 py-2', HEIGHT)} data-words>
      <div className="flex min-w-0 flex-1 flex-col justify-end overflow-hidden" aria-hidden={hidden || undefined}>
        {body}
      </div>
      {busy && tool ? (
        <span className="absolute right-2.5 top-1.5 inline-flex max-w-[60%] items-center gap-2 truncate rounded-full border border-line-strong bg-panel px-2.5 py-0.5 text-[11px] text-fg" data-tool-chip>
          <span className="truncate">{tool}</span>
          {words?.tool?.chars ? (
            <span className="h-1 w-10 shrink-0 overflow-hidden rounded-full bg-panel-3" aria-hidden>
              <span className="block h-full bg-answer transition-[width] duration-500" style={{ width: `${Math.min(100, 8 + Math.round(Math.sqrt(words.tool.chars) * 4))}%` }} />
            </span>
          ) : null}
        </span>
      ) : null}
      {summary ? <span className="sr-only">{summary}{answering && active ? `, ${int(active.tokens)} tokens` : ''}</span> : null}
    </div>
  )
}
