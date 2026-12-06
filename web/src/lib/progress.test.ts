import { describe, expect, it } from 'vitest'
import { clockOffset } from './clock'
import { prefillFrom, readingStart } from './progress'
import type { Flight, MetricsSample } from './types'

const sample = (t: number, state: string, read: number | null, total: number | null): MetricsSample => ({
  t,
  gpu: {},
  host: {},
  engine: { state, prompt_read: read, prompt_total: total },
  gw: {},
})

describe('prompt-reading progress', () => {
  it('uses the engine’s position and its speed over the last samples', () => {
    const h = [sample(10, 'reading', 1000, 10000), sample(12, 'reading', 1400, 10000), sample(14, 'reading', 1800, 10000)]
    const p = prefillFrom(h, null, 190)
    expect(p.reading).toBe(true)
    expect(p.fraction).toBeCloseTo(0.18)
    expect(p.speed).toBeCloseTo(200)
    expect(p.left).toBeCloseTo((10000 - 1800) / 200)
    expect(p.estimated).toBe(false)
  })

  it('estimates from the time spent and the measured speed when the engine reports no position', () => {
    const h = [sample(10, 'reading', null, null), sample(15, 'reading', null, null), sample(20, 'reading', null, null)]
    const p = prefillFrom(h, { prompt_tokens: 5778, elapsed_s: 10 }, 200)
    expect(p.estimated).toBe(true)
    expect(p.read).toBeCloseTo(2000)
    expect(p.left).toBeCloseTo((5778 - 2000) / 200)
  })

  it('is not reading when the engine is idle', () => {
    expect(prefillFrom([sample(1, 'idle', null, null)], null, 190).reading).toBe(false)
    expect(prefillFrom([], null, 190).reading).toBe(false)
  })
})

describe('readingStart', () => {
  const base = { inflight: {}, denied: [], seq: 0 }
  it('is when the gateway passed the request on: its arrival plus its hold', () => {
    const f = { rid: 'a', started_at: 100, held_ms: 2500 } as Flight
    expect(readingStart(f, { ...base, recent: [] })).toBe(102.5)
  })
  it('waits for a request that came before it and was still being answered', () => {
    const f = { rid: 'b', started_at: 100 } as Flight
    const before = { rid: 'a', started_at: 90, ended_at: 107, kind: 'chat' } as Flight
    const after = { rid: 'c', started_at: 101, ended_at: 120, kind: 'chat' } as Flight      // came after it: not ahead
    const other = { rid: 'd', started_at: 95, ended_at: 130, kind: 'models' } as Flight      // takes no engine time
    expect(readingStart(f, { ...base, recent: [before, after, other] })).toBe(107)
  })
})

describe('clockOffset', () => {
  it('holds steady through network jitter and follows a real change', () => {
    const a = clockOffset(null, 1000, 1003.2)
    expect(clockOffset(a, 1001, 1004.5)).toBe(a)
    expect(clockOffset(a, 1002, 1009)).toBeCloseTo(7)
  })
})
