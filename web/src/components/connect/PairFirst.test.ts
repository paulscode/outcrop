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

const { PairFirst, arrivedFrom } = await import('./PairFirst')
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
  it('numbers the steps in the order they are done: open pairing, type the name on the computer, approve', () => {
    const out = html()
    const at = (t: string) => out.indexOf(t)
    expect(at('Open pairing here')).toBeGreaterThan(0)
    expect(at('Open pairing here')).toBeLessThan(at('data-testid="pair-open"'))
    expect(at('data-testid="pair-open"')).toBeLessThan(at('type this server&#x27;s name'))
    expect(at('type this server&#x27;s name')).toBeLessThan(at('Approve the computer here when it asks'))
    expect(out).toContain('then type the code&#x27;s last four characters')
    expect(out).toContain('Its request shows here once pairing is open and the computer asks.')
    // the step's heading can take the focus, and one status region is there from the start
    expect(out).toMatch(/<h2 id="pf-title" tabindex="-1"/)
    expect(out).toContain('data-testid="pair-status"')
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
    expect(out).not.toContain('Its request shows here once')
    // Connected only for a token approved on this page: nothing approved here yet
    expect(out).not.toContain('data-testid="pair-connected"')
    expect(out).not.toContain('Approved as')
  })
})

describe('Connected', () => {
  const approved = [{ name: 'my-laptop', id: 'tok_new' }]
  it("is a request of the token approved here, by its id, that worked", () => {
    expect(arrivedFrom(approved, { type: 'request.end', token_id: 'tok_new', status: 200, client_ip: '192.0.2.73', app: 'Fieldbook' })).toEqual({
      name: 'my-laptop',
      ip: '192.0.2.73',
      app: 'Fieldbook',
    })
  })
  it('is not a request of another token, even one with the same name (the one Replace revokes)', () => {
    expect(arrivedFrom(approved, { type: 'request.end', token_id: 'tok_old', status: 200 })).toBeNull()
    expect(arrivedFrom(approved, { type: 'request.end', token_id: null, status: 200 })).toBeNull()
    expect(arrivedFrom([{ name: 'my-laptop' }], { type: 'request.end', token_id: 'tok_new', status: 200 })).toBeNull()
  })
  it('is not a refused request, nor one still running', () => {
    expect(arrivedFrom(approved, { type: 'request.end', token_id: 'tok_new', status: 401 })).toBeNull()
    expect(arrivedFrom(approved, { type: 'request.start', token_id: 'tok_new' })).toBeNull()
  })
})
