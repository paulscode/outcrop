// Connect's Pair a device and HTTPS for apps panels, rendered to HTML with the console's answers stubbed.
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ConnectHttps, PairingState } from '@/lib/types'

const state: { pairing: PairingState | undefined; https: ConnectHttps | undefined } = { pairing: undefined, https: undefined }

vi.mock('@/lib/queries', () => ({
  qk: { pairing: ['pairing'], tokens: ['tokens'], connectHttps: ['connect-https'] },
  queryClient: { setQueryData: () => {}, invalidateQueries: () => {} },
  usePairing: () => ({ data: state.pairing, error: null }),
  useTokens: () => ({ data: [] }),
  useConnectHttps: () => ({ data: state.https }),
  useServerState: () => ({ data: { urls: { addresses: ['192.0.2.20'], hostname: 'your-server.local', openai_port: 8080 } } }),
}))
vi.mock('@/lib/live', () => ({ useLiveTopic: () => {} }))

const { PairDevice, HttpsForApps } = await import('./PairDevice')

const now = Date.now() / 1000
const closed: PairingState = { open: false, until: null, opened_at: null, by: null, multi: false, max_s: 600, requests: [] }

function html(el: (props: never) => unknown) {
  return renderToStaticMarkup(createElement(el as never))
}

describe('Pair a device', () => {
  beforeEach(() => {
    state.pairing = closed
  })
  it('offers to open pairing while it is closed', () => {
    const out = html(PairDevice)
    expect(out).toContain('Open pairing for 10 minutes')
    expect(out).toContain('More than one computer')
    expect(out).not.toContain('data-testid="pair-close"')
  })
  it('lists who asks with half the code, and the time left', () => {
    state.pairing = {
      ...closed,
      open: true,
      until: now + 300,
      opened_at: now,
      by: 'dev',
      requests: [
        { id: 'pr_1', name: 'my-laptop', ip: '192.0.2.73', app: 'Fieldbook', wants: ['inference', 'web'], code: 'WXYZ', created_at: now, state: 'waiting', subnet: null, approved: null },
        {
          id: 'pr_2', name: 'desk', ip: '192.0.2.74', app: 'unknown', wants: ['inference'], code: 'ABCD', created_at: now, state: 'approved', subnet: null,
          approved: { name: 'desk', scopes: ['inference'], networks: ['192.0.2.74/32'], expires_s: null, expires_on: null, replace: false, by: 'dev', collect_by: now + 100 },
        },
      ],
    }
    const out = html(PairDevice)
    expect(out).toMatch(/data-testid="pair-left"[^>]*>(5:00|4:59)</)
    expect(out).toContain('WXYZ-····')
    expect(out).toContain('my-laptop')
    expect(out).toContain('wants the model and web tools')
    expect(out).toContain('· Fieldbook')
    expect(out).toContain('approved as desk; waiting for the computer to collect it')
    expect(out.match(/data-testid="pair-approve-open"/g)).toHaveLength(1)
  })
  it('says the window to a screen reader once, not its countdown', () => {
    state.pairing = { ...closed, open: true, until: now + 300, opened_at: now, by: 'dev' }
    const out = html(PairDevice)
    expect(out).toMatch(/role="status"[^>]*>Pairing is open</)
    // one live region, that one: the ticking time left is not in one
    expect(out.match(/aria-live/g)).toHaveLength(1)
    state.pairing = { ...closed, open: true, until: now + 45, opened_at: now, by: 'dev' }
    expect(html(PairDevice)).toMatch(/role="status"[^>]*>Pairing closes in a minute</)
  })
  it('says it is waiting when the window is open and nobody asked', () => {
    state.pairing = { ...closed, open: true, until: now + 600, opened_at: now, by: 'dev' }
    expect(html(PairDevice)).toContain('Waiting for a computer to ask')
  })
})

describe('HTTPS for apps', () => {
  const fp = Array.from({ length: 32 }, (_, i) => i.toString(16).padStart(2, '0').toUpperCase()).join(':')
  it('shows the fingerprint grouped and where the CA is', () => {
    state.https = { port: 8443, ca: '/v1/outcrop/ca.crt', ca_sha256: fp, ca_from: 'console', startos: false }
    const out = html(HttpsForApps)
    expect(out).toContain('port 8443')
    expect(out).toContain('00:01:02:03')
    expect(out).toContain('1C:1D:1E:1F')
    expect(out).toContain('http://192.0.2.20:8080/v1/outcrop/ca.crt')
    expect(out).toContain('own CA')
  })
  it("says to trust StartOS's root when the server cannot give it", () => {
    state.https = { port: 49443, ca: null, ca_sha256: null, ca_from: null, startos: true }
    const out = html(HttpsForApps)
    expect(out).toContain('could not read StartOS&#x27;s root CA')
    expect(out).not.toContain('data-testid="https-fingerprint"')
  })
  it('says when there is no HTTPS port', () => {
    state.https = { port: null }
    expect(html(HttpsForApps)).toContain('has no HTTPS port')
  })
})
