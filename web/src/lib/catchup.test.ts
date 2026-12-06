import { describe, expect, it } from 'vitest'
import { catchUpWords } from './catchup'
import type { SwitchState } from './types'

describe('catch-up', () => {
  it('says what ended while the connection was down, in one sentence', () => {
    const rows = [
      { route_class: 'inference', status: 200, outcome: 'ok', output_tokens: 40, ended_at: 110 },
      { route_class: 'inference', status: 200, outcome: 'ok', output_tokens: 12, ended_at: 120 },
      { route_class: 'inference', status: 200, outcome: 'client_gone', output_tokens: 3, ended_at: 125 },
      { route_class: 'inference', status: 200, outcome: 'ok', output_tokens: 0, ended_at: 126 },          // /v1/models
      { route_class: 'admin', status: 200, outcome: 'ok', output_tokens: null, ended_at: 127 },
      { route_class: 'inference', status: 200, outcome: 'ok', output_tokens: 9, ended_at: 90 },           // before the drop
    ]
    const sw = { to: 'balanced', status: 'done', ended_at: 130 } as SwitchState
    expect(catchUpWords(rows, sw, 100)).toBe(
      'While the connection was down: 2 answers, 1 request that did not finish and the switch to balanced finished.')
    expect(catchUpWords([], { to: 'speed', status: 'done', ended_at: 50 } as SwitchState, 100)).toBeNull()
  })
})
