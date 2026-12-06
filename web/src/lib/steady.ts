// A time left that counts down steadily (after LocalMotion's figures.ts): see lib/figures.ts.

import { useRef } from 'react'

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

