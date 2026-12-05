import { describe, expect, it } from 'vitest'
import { CODE_ALPHABET, codeComplete, freeName, groupedFingerprint, left, nameChoice, networkOptions, normCode, shownCode, wantsText } from './pairing'

describe('the code', () => {
  it('has 31 characters, none that can be confused', () => {
    expect(CODE_ALPHABET).toHaveLength(31)
    for (const c of '0O1IL') expect(CODE_ALPHABET).not.toContain(c)
  })
  it('is typed in any case, with or without a dash or spaces', () => {
    expect(normCode(' ab-c d ')).toBe('ABCD')
    expect(codeComplete('k7m9')).toBe(true)
    expect(codeComplete('K7M')).toBe(false)
    expect(codeComplete('K7M9X')).toBe(false)
    expect(codeComplete('K0M9')).toBe(false)
    expect(codeComplete('KLM9')).toBe(false)
  })
  it('shows only the first half in the list', () => {
    expect(shownCode({ code: 'WXYZ' })).toBe('WXYZ-····')
  })
})

describe('the network', () => {
  it('offers the LAN subnet first when there is one', () => {
    const o = networkOptions({ subnet: '192.0.2.0/24', ip: '192.0.2.73' })
    expect(o.map((x) => x.value)).toEqual(['subnet', 'address'])
    expect(o[0].label).toContain('192.0.2.0/24')
    expect(o[1].label).toContain('192.0.2.73')
  })
  it('offers only the address otherwise, and says why', () => {
    const o = networkOptions({ subnet: null, ip: '127.0.0.1' })
    expect(o.map((x) => x.value)).toEqual(['address'])
    expect(o[0].hint).toMatch(/proxy/)
    expect(o[0].hint).not.toMatch(/pair again/)
  })
  it('says that a changing IPv6 address means pairing again', () => {
    const o = networkOptions({ subnet: null, ip: '2001:db8::10' })
    expect(o[0].hint).toMatch(/IPv6 address often changes.*must pair again/)
  })
})

describe('the name', () => {
  const active = new Set(['my-laptop', 'my-laptop-2'])
  it('is taken or free', () => {
    expect(nameChoice('my-laptop', active)).toBe('taken')
    expect(nameChoice(' desk ', active)).toBe('free')
  })
  it('finds another free name', () => {
    expect(freeName('my-laptop', active)).toBe('my-laptop-3')
    expect(freeName('desk', active)).toBe('desk')
  })
})

describe('words and time', () => {
  it('says what was asked for', () => {
    expect(wantsText(['inference'])).toBe('the model')
    expect(wantsText(['inference', 'web'])).toBe('the model and web tools')
    expect(wantsText(['inference', 'switch'])).toBe("the model and switching the server's model")
    expect(wantsText(['inference', 'web', 'switch'])).toBe("the model, web tools and switching the server's model")
  })
  it('counts down in minutes and seconds', () => {
    expect(left(1000 + 600, 1000)).toBe('10:00')
    expect(left(1000 + 61.4, 1000)).toBe('1:01')
    expect(left(900, 1000)).toBe('0:00')
    expect(left(null, 1000)).toBe('0:00')
  })
  it('groups a fingerprint for comparing', () => {
    const fp = Array.from({ length: 32 }, (_, i) => i.toString(16).padStart(2, '0').toUpperCase()).join(':')
    const g = groupedFingerprint(fp)
    expect(g).toHaveLength(8)
    expect(g[0]).toBe('00:01:02:03')
    expect(g.join(':')).toBe(fp)
  })
})
