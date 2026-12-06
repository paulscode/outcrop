import { describe, expect, it } from 'vitest'
import { reduceWords, tail, toolWords, type WordsState } from './words'

const empty: WordsState = { live: {}, last: null }

describe('live words', () => {
  it('follows a request from its snapshot to its end, and forgets one turned off', () => {
    let s = reduceWords(empty, 'words.snapshot', { live: [{ rid: 'a', thinking: 't', answer: '', tool: null }], last: null })
    s = reduceWords(s, 'words', { rid: 'a', thinking: 't', answer: 'Hello', tool: null })
    expect(s.live.a.answer).toBe('Hello')
    s = reduceWords(s, 'words', { rid: 'a', ended: true, ended_at: 100 })
    expect(s.live).toEqual({})
    expect(s.last?.answer).toBe('Hello')
    expect(s.last?.ended_at).toBe(100)
    s = reduceWords(s, 'words', { rid: 'b', thinking: '', answer: 'x', tool: null })
    s = reduceWords(s, 'words', { rid: 'b', gone: true })
    expect(s.live.b).toBeUndefined()
  })
  it('says tool calls in plain words, and an app’s by its name', () => {
    expect(toolWords({ name: 'mcp__web__web_search', chars: 20, args: '{"query": "basalt columns' })).toBe('Searching the web for “basalt columns”')
    expect(toolWords({ name: 'open_page', chars: 30, args: '{"url": "https://example.com/a"}' })).toBe('Reading a page: example.com')
    expect(toolWords({ name: 'read_file', chars: 5 })).toBe('Calling read_file')
    expect(toolWords(null)).toBeNull()
  })
  it('keeps the newest of a long text, from the start of a word', () => {
    const t = tail('one two three four five six', 12)
    expect(t.startsWith('…')).toBe(true)
    expect(t.length).toBeLessThanOrEqual(13)
  })
})
