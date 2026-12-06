import { describe, expect, it } from 'vitest'
import { clockOffset, currentRun } from './live-dense'
import { windowWords } from './WindowBar'

describe('dense views', () => {
  it('puts the server clock on the browser clock, held steady', () => {
    // the browser 5 s ahead of the server
    const a = clockOffset(null, 1000, 1005.1)
    expect(a).toBeCloseTo(5.1)
    expect(clockOffset(a, 1001, 1006.3)).toBe(a)          // jitter: unchanged, so steps already pulsed stay put
    expect(clockOffset(a, 1002, 1000)).toBeCloseTo(-2)    // the clock was set: follows it
  })

  it('takes the answer being written: the steps back to the last pause over 3 s', () => {
    const steps = [{ t: 1, n: 2 }, { t: 1.1, n: 1 }, { t: 9, n: 4 }, { t: 9.2, n: 3 }, { t: 9.4, n: 1 }]
    expect(currentRun(steps).map((s) => s.n)).toEqual([4, 3, 1])
    expect(currentRun([])).toEqual([])
  })
})


describe('its window', () => {
  it('says only the parts it knows', () => {
    expect(windowWords({ kept: 27169, read: 7326, written: 412 }, 262144)).toBe('27,169 from memory · 7,326 read · 412 written · of 262K')
    expect(windowWords({ prompt: 34495, written: 0 }, 262144)).toBe('34,495 in the prompt · of 262K')
    expect(windowWords({}, 262144)).toBe('')
  })
})
