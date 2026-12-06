// The server's clock in the browser, and a count of seconds that moves once a second, every second.
//
// Times from the server (a sample's `t`, a request's `started_at`) are on its clock; Date.now() is on the browser's.
// The two can differ by seconds, so a count of "seconds since" is the browser's clock less a steady offset, worked out
// from the samples as they arrive (the dense steps' replay does the same, components/overview/live-dense.tsx).

import { useEffect, useRef, useState } from 'react'
import { metricsStore } from './live'
import { useStore } from './store'

/** The browser's clock less the server's, from when the newest sample arrives; held steady (moved only when it drifts
 *  by over half a second), so what was drawn against it does not shift with every sample's network delay. */
export function clockOffset(prev: number | null, sampleT: number, nowS: number): number {
  const off = nowS - sampleT
  return prev === null || Math.abs(off - prev) > 0.5 ? off : prev
}

/** The steady offset (browser less server, seconds), kept current as samples arrive; 0 before the first. */
export function useServerOffset(): number {
  const t = useStore(metricsStore, (m) => m.latest?.t ?? null)
  const off = useRef<number | null>(null)
  if (t !== null) off.current = clockOffset(off.current, t, Date.now() / 1000)
  return off.current ?? 0
}

/** Whole seconds since `start` (the server's clock), or null without one. It changes exactly when another second has
 *  passed: checked four times a second against the clock, so it neither stalls behind the samples nor jumps ahead
 *  when one arrives late. */
export function useSecondsSince(start: number | null): number | null {
  const offset = useServerOffset()
  const count = () => (start === null ? null : Math.max(0, Math.floor(Date.now() / 1000 - offset - start)))
  const [secs, setSecs] = useState<number | null>(count)
  useEffect(() => {
    setSecs(count())
    if (start === null) return
    const id = setInterval(() => setSecs(count()), 250)
    return () => clearInterval(id)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [start, offset])
  return secs
}
