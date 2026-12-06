import { describe, expect, it } from 'vitest'
import { clockOffset } from './clock'
import { prefillFrom, readingStart, receiptOf } from './progress'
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

describe('reading between the engine’s chunk reports (measured on ai-twogpus, 2026-12-06)', () => {
  // a 27,169-token prompt: nothing for 38 s, then 8,192, 16,384, 24,576 about 20 s apart
  const h = (until: number) => {
    const out: MetricsSample[] = []
    for (let t = 0; t <= until; t++) {
      const read = t >= 80 ? 24576 : t >= 60 ? 16384 : t >= 38 ? 8192 : null
      out.push(sample(t, 'reading', read, read === null ? null : 27169))
    }
    return out
  }
  const live = { prompt_tokens: 27169 }
  it('estimates within the first chunk from the learned speed, before any report', () => {
    const p = prefillFrom(h(20), live, 316, { start: 0 })
    expect(p.estimated).toBe(true)
    expect(p.read).toBeCloseTo(20 * 316)
    expect(p.reported).toBeNull()
    expect(prefillFrom(h(37), live, 316, { start: 0 }).read).toBeLessThanOrEqual(8192)   // never past the first chunk
  })
  it('takes its speed from the reports, and moves on between them up to the chunk’s end', () => {
    const p = prefillFrom(h(70), live, 999, { start: 0 })
    expect(p.speed).toBeCloseTo(8192 / 22)              // 8,192 first seen at 38, 16,384 at 60
    expect(p.reported).toBe(16384)
    expect(p.read).toBeCloseTo(16384 + (8192 / 22) * 10)
    expect(p.estimated).toBe(true)
    const late = prefillFrom(h(79), live, 999, { start: 0, now: 200 })
    expect(late.read).toBeLessThan(24576)              // held below the end of the chunk being read
  })
})

describe('the receipt', () => {
  it('says what was read, how fast, and what the conversation cache saved', () => {
    // the measured extended prompt: 34,495 tokens, 27,169 from memory, read at about 316 tok/s
    const f = { rid: 'x', started_at: 0, prompt_tokens: 34495, reused_tokens: 27169, prefill_tok_s: 316 } as Flight
    const r = receiptOf(f, 316)!
    expect(r.read).toBe(7326)
    expect(r.secs).toBeCloseTo(7326 / 316)
    expect(r.saved).toBeCloseTo(27169 / 316)
    expect(receiptOf({ rid: 'y', started_at: 0 } as Flight, 316)).toBeNull()
    expect(receiptOf({ rid: 'z', started_at: 0, prompt_tokens: 500 } as Flight, 316)!.saved).toBeNull()
  })
})
