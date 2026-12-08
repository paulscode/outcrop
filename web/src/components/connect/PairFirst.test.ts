// Connect's pairing-first step (an app with `pairs`), rendered to HTML with the console's answers stubbed.
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { PairingState } from '@/lib/types'

const state: { hostname: string; port: number; pairing: PairingState } = { hostname: '', port: 8080, pairing: undefined as unknown as PairingState }

vi.mock('@/lib/queries', () => ({
  qk: { pairing: ['pairing'], tokens: ['tokens'] },
  queryClient: { setQueryData: () => {}, invalidateQueries: () => {} },
  usePairing: () => ({ data: state.pairing, error: null }),
  useTokens: () => ({ data: [] }),
  useServerState: () => ({
    data: { urls: { addresses: ['192.0.2.20'], hostname: state.hostname, openai: 'http://192.0.2.20:8080/v1', openai_port: state.port, ollama_port: 11434 } },
  }),
}))
vi.mock('@/lib/live', () => ({ useLiveTopic: () => {} }))

const { PairFirst } = await import('./PairFirst')
const { appById } = await import('@/lib/apps')

const closed: PairingState = { open: false, until: null, opened_at: null, by: null, multi: false, max_s: 600, requests: [] }
const fb = appById('fieldbook')!
const html = () => renderToStaticMarkup(createElement(PairFirst, { app: fb, onByHand: () => {} }))

describe('Connect Fieldbook by pairing', () => {
  beforeEach(() => {
    state.hostname = 'your-server.local'
    state.port = 8080
    state.pairing = closed
  })
  it("leads with pairing: the heading, the server's name to type, where to type it", () => {
    const out = html()
    expect(out).toContain('Connect Fieldbook by pairing')
    expect(out).toMatch(/data-testid="pair-server"[^>]*>your-server\.local</)
    expect(out).toContain('Fieldbook panel: type it and click')
    expect(out).toContain('fieldbook setup --server your-server.local')
    expect(out).toContain('Copy the server&#x27;s name')
  })
  it('gives the port with the name when the API is not on 8080, and the address where there is no name', () => {
    state.port = 18080
    expect(html()).toMatch(/data-testid="pair-server"[^>]*>your-server\.local:18080</)
    state.hostname = ''
    const out = html()
    expect(out).toMatch(/data-testid="pair-server"[^>]*>192\.0\.2\.20:18080</)
    expect(out).toContain('compare this server&#x27;s HTTPS fingerprint')
  })
  it('has the pairing controls inline, and the token by hand as the second way', () => {
    const out = html()
    expect(out).toContain('data-testid="pair-open"')
    expect(out).toContain('Open pairing for 10 minutes')
    expect(out).not.toContain('>Pair a device<')
    expect(out).toContain('data-testid="connect-by-hand"')
    expect(out).toContain('Make a token by hand instead')
  })
  it('lists a computer asking, with Approve and Reject', () => {
    const now = Date.now() / 1000
    state.pairing = {
      ...closed,
      open: true,
      until: now + 300,
      opened_at: now,
      by: 'dev',
      requests: [{ id: 'pr_1', name: 'my-laptop', ip: '192.0.2.73', app: 'Fieldbook', wants: ['inference'], code: 'WXYZ', created_at: now, state: 'waiting', subnet: null, approved: null }],
    }
    const out = html()
    expect(out).toContain('WXYZ-····')
    expect(out).toContain('data-testid="pair-approve-open"')
    expect(out).toContain('Reject')
  })
})
