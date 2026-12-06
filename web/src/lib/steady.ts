// A time left that counts down steadily (after LocalMotion's figures.ts): see lib/figures.ts.

import { useEffect, useRef, useState } from 'react'

export interface Shown {
  key: string
  left: number
  at: number
}

/** The time left to show (pure, for tests).  `prev`: what was shown for the same `key` and when.  A new estimate a
 *  little above where the countdown has got to is not shown (it would climb back by a second or two); one well above
 *  it (by more than 5 s and a fifth) is a real change, and is. */
export function steadyLeft(prev: Shown | null, key: string, left: number, now: number): Shown {
  if (!prev || prev.key !== key) return { key, left, at: now }
  const projected = Math.max(0, prev.left - (now - prev.at))
  if (left > projected && left - projected <= Math.max(5, projected * 0.2)) return { key, left: projected, at: now }
  return { key, left, at: now }
}

/** `left` held steady for `key` (a request, a switch). */
export function useSteadyLeft(key: string | null, left: number | null): number | null {
  const prev = useRef<Shown | null>(null)
  if (key === null || left === null) {
    prev.current = null
    return left
  }
  prev.current = steadyLeft(prev.current, key, left, Date.now() / 1000)
  return prev.current.left
}


/** A busy state held for `ms` before the idle one replaces it (internal plan §5: no flicker): an agent's turns come one
 *  after another, with a moment of idle between that would flash the hero.  Any move to a busy state shows at once.
 *  Depends on the state's key alone: the caller may build a new object every render. */
export function useSettledIdle<T extends { key: string }>(w: T, ms = 1500): T {
  const busy = useRef<T | null>(w.key === 'idle' ? null : w)
  const [idleSettled, setIdleSettled] = useState(w.key === 'idle')
  useEffect(() => {
    if (w.key !== 'idle') {
      setIdleSettled(false)
      return
    }
    const id = setTimeout(() => setIdleSettled(true), ms)
    return () => clearTimeout(id)
  }, [w.key, ms])
  if (w.key !== 'idle') busy.current = w
  return w.key === 'idle' && !idleSettled && busy.current ? busy.current : w
}
