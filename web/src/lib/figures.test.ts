import { describe, expect, it } from 'vitest'
import { nowFigure, steadyLeft, titleFor } from './figures'
import type { Prefill } from './progress'

const NONE: Prefill = { reading: false, read: null, total: null, fraction: null, speed: null, left: null, elapsed: null, estimated: false, cap: 8192, reported: null }
const base = { prefill: NONE, tokS: null, switching: null, readSecs: null, running: 0, waiting: 0, lost: false }

describe('steadyLeft', () => {
  it('never climbs back a little, but takes a real change', () => {
    let s = steadyLeft(null, 'p', 30, 100)
    s = steadyLeft(s, 'p', 31, 102)               // the estimate wobbled up: the countdown goes on from 28
    expect(s.left).toBe(28)
    s = steadyLeft(s, 'p', 26, 103)               // down is always taken
    expect(s.left).toBe(26)
    s = steadyLeft(s, 'p', 60, 104)               // far above: a real change
    expect(s.left).toBe(60)
    expect(steadyLeft(s, 'other', 90, 105).left).toBe(90)   // another prompt starts fresh
  })
})

describe('nowFigure and the title', () => {
  it('says what it is doing in one figure', () => {
    const reading = nowFigure({ ...base, words: { key: 'reading', label: 'Reading the prompt', tone: 'read' },
      prefill: { ...NONE, reading: true, fraction: 0.414, estimated: false } })
    expect(reading.figure).toBe('41%')
    expect(titleFor(reading)).toBe('Reading 41% · Outcrop')
    const counting = nowFigure({ ...base, words: { key: 'reading', label: 'Reading the prompt', tone: 'read' }, readSecs: 12 })
    expect(titleFor(counting)).toBe('Reading 12 s · Outcrop')
    const answering = nowFigure({ ...base, words: { key: 'answering', label: 'Answering', tone: 'answer' }, tokS: 45.6 })
    expect(titleFor(answering)).toBe('Answering 46 tok/s · Outcrop')
    const sw = nowFigure({ ...base, words: { key: 'switching', label: 'Switching preset', tone: 'warn' }, switching: { to: 'balanced', fraction: 0.62 } })
    expect(titleFor(sw)).toBe('Switching to balanced 62% · Outcrop')
    expect(sw.fraction).toBe(0.62)
  })
  it('says the connection is lost, and nothing else, and stays quiet when idle', () => {
    const lost = nowFigure({ ...base, words: { key: 'answering', label: 'Answering', tone: 'answer' }, tokS: 40, lost: true })
    expect(titleFor(lost)).toBe('Connection lost · Outcrop')
    expect(titleFor(nowFigure({ ...base, words: { key: 'idle', label: 'Idle', tone: 'ok' } }))).toBe('Outcrop')
  })
})
