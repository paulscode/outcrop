import { Laptop, Lock, ShieldCheck, X } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { toast } from 'sonner'
import { api, ApiError } from '@/lib/api'
import { useLiveTopic, type LiveMsg } from '@/lib/live'
import { codeComplete, freeName, groupedFingerprint, left, nameChoice, networkOptions, normCode, shownCode, wantLabel, wantsText, type Network } from '@/lib/pairing'
import { qk, queryClient, useConnectHttps, usePairing, useServerState, useTokens } from '@/lib/queries'
import type { PairingState, PairRequest } from '@/lib/types'
import { Button } from '@/components/ui/button'
import { Checkbox, RadioGroup, RadioItem } from '@/components/ui/controls'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Field, Input, Select } from '@/components/ui/input'
import { Badge, CopyButton, LiveRegion, Panel, PanelHeader } from '@/components/ui/misc'

const EXPIRY = [
  { value: '30d', label: 'in 30 days' },
  { value: '90d', label: 'in 90 days' },
  { value: '365d', label: 'in a year' },
  { value: 'never', label: 'never' },
]

function useNow(on: boolean) {
  const [now, setNow] = useState(() => Date.now() / 1000)
  useEffect(() => {
    if (!on) return
    const t = setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => clearInterval(t)
  }, [on])
  return now
}

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

/** Approving one computer: the four characters from its screen, what it may do, from where, until when, its name. */
/** A token approved here: its name and id (the id is absent from a gateway older than the console's pairing ids). */
export interface Approved {
  name: string
  id?: string
}

function ApproveDialog({ req, active, onClose, onApproved }: { req: PairRequest; active: Set<string>; onClose: () => void; onApproved?: (a: Approved) => void }) {
  const options = networkOptions(req)
  const [code, setCode] = useState('')
  const [scopes, setScopes] = useState<string[]>(req.wants)
  const [network, setNetwork] = useState<Network>(options[0].value)
  const [expires, setExpires] = useState('90d')
  const [name, setName] = useState(req.name)
  const [replace, setReplace] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const taken = nameChoice(name, active) === 'taken'

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const r = await api.post<{ request?: PairRequest }>(`/api/pairing/${encodeURIComponent(req.id)}/approve`, {
        code: normCode(code),
        scopes,
        network,
        expires,
        name: name.trim(),
        replace: taken && replace,
      })
      toast.success(`${name.trim()} approved: the computer collects its token now`)
      onApproved?.({ name: r.request?.approved?.name ?? name.trim(), id: r.request?.approved?.token_id })
      void queryClient.invalidateQueries({ queryKey: qk.pairing })
      void queryClient.invalidateQueries({ queryKey: qk.tokens })
      onClose()
    } catch (e2) {
      if (!(e2 instanceof ApiError && e2.reauth)) setError(errorText(e2))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onOpenChange={(o) => (o ? null : onClose())}>
      <DialogContent aria-describedby="pair-approve-desc">
        <DialogHeader>
          <DialogTitle>Approve {req.name}</DialogTitle>
          <DialogDescription id="pair-approve-desc">
            From <span className="num">{req.ip}</span>
            {req.app && req.app !== 'unknown' ? ` (${req.app})` : ''}, asking for {wantsText(req.wants)}. Type the last four characters of the code on
            that computer's screen: a request you did not start has another code.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="grid gap-4">
          <Field label="The code on the computer's screen" htmlFor="pair-code">
            <div className="flex items-center gap-2">
              <span className="num rounded-md bg-sunken px-2.5 py-1.5 text-[15px] tracking-widest text-muted">{req.code}-</span>
              <Input
                id="pair-code"
                data-testid="pair-code"
                value={code}
                onChange={(e) => setCode(e.target.value)}
                maxLength={6}
                autoFocus
                autoComplete="off"
                spellCheck={false}
                placeholder="····"
                className="num w-28 text-[15px] uppercase tracking-widest"
                aria-label={`The last four characters after ${req.code}-`}
              />
            </div>
          </Field>
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-[13px] font-medium">What it may do</legend>
            {req.wants.map((s) => (
              <label key={s} className="flex items-start gap-2.5 text-[13px]">
                <Checkbox
                  checked={scopes.includes(s)}
                  onCheckedChange={(c) => setScopes(c === true ? [...new Set([...scopes, s])] : scopes.filter((x) => x !== s))}
                  className="mt-0.5"
                  aria-label={wantLabel(s).label}
                />
                <span>
                  <span className="font-medium">{wantLabel(s).label}</span> <span className="text-faint">{wantLabel(s).hint}</span>
                </span>
              </label>
            ))}
          </fieldset>
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-[13px] font-medium">From where</legend>
            <RadioGroup value={network} onValueChange={(v) => setNetwork(v as Network)} aria-label="From where">
              {options.map((o) => (
                <label key={o.value} className="flex items-start gap-2.5 text-[13px]">
                  <RadioItem value={o.value} className="mt-0.5" aria-label={o.label} />
                  <span>
                    <span className="font-medium">{o.label}</span> <span className="block text-xs text-faint">{o.hint}</span>
                  </span>
                </label>
              ))}
            </RadioGroup>
          </fieldset>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Token name" htmlFor="pair-name">
              <Input id="pair-name" value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" spellCheck={false} />
            </Field>
            <Field label="Expires" htmlFor="pair-exp">
              <Select id="pair-exp" value={expires} onChange={(e) => setExpires(e.target.value)}>
                {EXPIRY.map((x) => (
                  <option key={x.value} value={x.value}>
                    {x.label}
                  </option>
                ))}
              </Select>
            </Field>
          </div>
          {taken ? (
            <div className="grid gap-2 rounded-lg border border-warn/30 bg-warn-bg p-3 text-[13px]" data-testid="pair-taken">
              <p>A token named {name.trim()} exists already.</p>
              <label className="flex items-center gap-2.5">
                <Checkbox checked={replace} onCheckedChange={(c) => setReplace(c === true)} aria-label={`Replace ${name.trim()}`} />
                <span>
                  Replace <b>{name.trim()}</b>: its token is revoked once this computer has collected the new one
                </span>
              </label>
              {!replace ? (
                <button type="button" className="link justify-self-start text-xs" onClick={() => setName(freeName(name.trim(), active))}>
                  Use {freeName(name.trim(), active)} instead
                </button>
              ) : null}
            </div>
          ) : null}
          <p className="text-xs text-muted">It works on the API port only (and its HTTPS twin), never the Ollama port. You can limit or revoke it on Access at any time.</p>
          {error ? (
            <p className="rounded-md border border-error/30 bg-error-bg px-3 py-2 text-[13px]" role="alert">
              {error}
            </p>
          ) : null}
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" variant="primary" loading={busy} disabled={!codeComplete(code) || scopes.length === 0 || !name.trim() || (taken && !replace)} data-testid="pair-approve">
              Approve
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

/** Pairing's state and actions, shared by its window (open, the time left, close) and its requests (approve, reject),
 * which Connect's pairing-first step shows as separate steps. */
export function usePairingControls() {
  const { data: p, error } = usePairing()
  const { data: tokens } = useTokens()
  const [busy, setBusy] = useState(false)
  const now = useNow(!!p && (p.open || p.requests.length > 0))
  const active = useMemo(() => new Set((tokens ?? []).filter((t) => t.status === 'active').map((t) => t.name)), [tokens])
  useLiveTopic('pairing', (m: LiveMsg) => {
    const d = m.d as Partial<PairingState>
    queryClient.setQueryData<PairingState>(qk.pairing, (old) => (old ? { ...old, ...d } : (d as PairingState)))
  })

  const act = async (path: string, body: unknown = {}) => {
    setBusy(true)
    try {
      const r = await api.post<PairingState>(path, body)
      queryClient.setQueryData<PairingState>(qk.pairing, (old) => ({ ...old, ...r }))
    } catch (e) {
      if (!(e instanceof ApiError && e.reauth)) toast.error(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const open = !!p?.open && (p.until ?? 0) > now
  return { p, error, busy, now, active, act, open, waiting: p?.requests ?? [] }
}
export type PairingControls = ReturnType<typeof usePairingControls>

/** What a screen reader hears of the window: that it opened, a minute before it closes, and that it closed; never
 * the ticking countdown.  The region stays mounted; only its text changes, at those three moments. */
function windowWords(c: PairingControls, wasOpen: boolean): string {
  if (!c.open) return wasOpen ? 'Pairing is closed' : ''
  return (c.p?.until ?? 0) - c.now <= 60 ? 'Pairing closes in a minute' : 'Pairing is open'
}

/** Pairing's window: Open pairing for 10 minutes (and More than one computer) while closed; open, the time left and Close. */
export function PairWindow({ c, intro }: { c: PairingControls; intro?: React.ReactNode }) {
  const [multi, setMulti] = useState(false)
  const [wasOpen, setWasOpen] = useState(false)
  useEffect(() => {
    if (c.open) setWasOpen(true)
  }, [c.open])
  return (
    <div className="grid gap-3">
      <LiveRegion message={windowWords(c, wasOpen)} />
      {c.error ? (
        <p className="text-[13px] text-error" role="alert">
          {errorText(c.error)}
        </p>
      ) : !c.open ? (
        <div className="grid gap-3">
          {intro ? <p className="text-[13px] text-muted">{intro}</p> : null}
          <div className="flex flex-wrap items-center gap-3">
            <Button variant="primary" loading={c.busy} onClick={() => c.act('/api/pairing/open', { minutes: 10, multi })} data-testid="pair-open">
              Open pairing for 10 minutes
            </Button>
            <label className="flex items-center gap-2 text-[13px]">
              <Checkbox checked={multi} onCheckedChange={(v) => setMulti(v === true)} aria-label="More than one computer" />
              More than one computer
            </label>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2 text-[13px]">
          <Badge tone="ok">open</Badge>
          <span>
            <span className="num" data-testid="pair-left">
              {left(c.p?.until, c.now)}
            </span>{' '}
            left{c.p?.multi ? ', for several computers' : ', until one computer is approved'}
          </span>
          <Button variant="ghost" size="sm" className="ml-auto" loading={c.busy} onClick={() => c.act('/api/pairing/close')} data-testid="pair-close">
            <X /> Close
          </Button>
        </div>
      )}
    </div>
  )
}

/** The computers asking: half their code, Approve… (the four characters, in ApproveDialog) and Reject.  `idle`: what
 * shows while nobody asks and pairing is closed. */
export function PairRequests({ c, onApproved, idle }: { c: PairingControls; onApproved?: (a: Approved) => void; idle?: React.ReactNode }) {
  const [approving, setApproving] = useState<PairRequest | null>(null)
  return (
    <>
      {c.waiting.length ? (
        <ul className="grid gap-2" aria-label="Computers asking to pair">
          {c.waiting.map((r) => (
            <li key={r.id} className="flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-lg border border-line bg-panel-2/50 p-3 text-[13px]" data-testid="pair-request">
              <span className="num rounded-md bg-sunken px-2 py-1 tracking-widest">{shownCode(r)}</span>
              <span className="min-w-0">
                <span className="font-medium">{r.name}</span> <span className="num text-faint">· {r.ip}</span>
                {r.app && r.app !== 'unknown' ? <span className="text-faint"> · {r.app}</span> : null}
                <span className="text-faint"> · wants {wantsText(r.wants)}</span>
              </span>
              {r.state === 'approved' && r.approved ? (
                <span className="ml-auto text-xs text-muted" data-testid="pair-approved">
                  approved as {r.approved.name}; waiting for the computer to collect it ({left(r.approved.collect_by, c.now)})
                </span>
              ) : (
                <span className="ml-auto flex gap-1.5">
                  <Button size="sm" variant="primary" onClick={() => setApproving(r)} data-testid="pair-approve-open">
                    Approve…
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => c.act(`/api/pairing/${encodeURIComponent(r.id)}/reject`)}>
                    Reject
                  </Button>
                </span>
              )}
            </li>
          ))}
        </ul>
      ) : c.open ? (
        <p className="text-[13px] text-faint">Waiting for a computer to ask…</p>
      ) : idle ? (
        <p className="text-[13px] text-faint">{idle}</p>
      ) : null}
      {approving ? <ApproveDialog req={approving} active={c.active} onClose={() => setApproving(null)} onApproved={onApproved} /> : null}
    </>
  )
}

/** Connect → Pair a device: open a window, see who asks, approve or reject. */
export function PairDevice() {
  const c = usePairingControls()
  return (
    <Panel id="pair" data-testid="pair-panel">
      <PanelHeader icon={<Laptop />} title="Pair a device" meta="a computer asks for a token; you approve it here" />
      <div className="grid gap-3 p-4">
        <PairWindow
          c={c}
          intro={
            <>
              On the computer, run <code className="text-fg">fieldbook setup</code> (or any app that pairs with Outcrop). It asks this server for a token, you see it
              here, and you approve it by typing four characters from its screen. The token then goes straight to that computer: nothing to copy.
            </>
          }
        />
        <PairRequests c={c} />
      </div>
    </Panel>
  )
}

/** Connect: the API over HTTPS, its CA and the CA's fingerprint, for apps that should not send their token in the clear. */
export function HttpsForApps() {
  const { data: h } = useConnectHttps()
  const { data: st } = useServerState()
  if (!h) return null
  const host = st?.urls.addresses?.[0] ?? st?.urls.hostname ?? window.location.hostname
  const httpBase = st ? `http://${host.includes(':') ? `[${host}]` : host}:${st.urls.openai_port}` : ''
  return (
    <Panel data-testid="https-panel">
      <PanelHeader icon={<Lock />} title="HTTPS for apps" meta={h.port ? `port ${h.port}` : 'not on this server'} />
      <div className="grid gap-3 p-4 text-[13px]">
        {!h.port ? (
          <p className="text-muted">This server's API has no HTTPS port: apps use plain HTTP on the LAN, with their token in the clear.</p>
        ) : (
          <>
            <p className="text-muted">
              The API also answers over HTTPS on port <span className="num text-fg">{h.port}</span>. An app that trusts the certificate authority below sends its
              token encrypted. Apps that pair with this server get its fingerprint with their token and check it themselves.
            </p>
            {h.ca_sha256 ? (
              <div className="grid gap-2">
                <span className="text-xs text-faint">
                  {h.ca_from === 'startos' ? "StartOS's root CA" : "This server's own CA"} · SHA-256 fingerprint: compare it with what the app or your device shows
                </span>
                <div className="flex items-start gap-2">
                  <code className="num grid grid-cols-2 gap-x-3 rounded-md bg-sunken px-3 py-2 text-[12.5px] sm:grid-cols-4" data-testid="https-fingerprint" aria-label={h.ca_sha256}>
                    {groupedFingerprint(h.ca_sha256).map((g) => (
                      <span key={g}>{g}</span>
                    ))}
                  </code>
                  <CopyButton value={h.ca_sha256} label="Copy the fingerprint" size="xs" />
                </div>
                {httpBase ? (
                  <p className="text-xs text-muted">
                    <ShieldCheck className="mr-1 inline size-3.5 align-[-2px]" aria-hidden />
                    The certificate itself:{' '}
                    <a className="link num" href={`${httpBase}${h.ca}`} download>
                      {httpBase}
                      {h.ca}
                    </a>
                  </p>
                ) : null}
              </div>
            ) : (
              <p className="rounded-md border border-warn/30 bg-warn-bg px-3 py-2">
                {h.startos
                  ? "The certificate on this port is StartOS's. This server could not read StartOS's root CA: download it from StartOS itself, and trust it on the computer."
                  : 'No certificate authority is available for this port.'}
              </p>
            )}
          </>
        )}
      </div>
    </Panel>
  )
}
