import { CheckCircle2, KeyRound, Laptop } from 'lucide-react'
import { useEffect, useState } from 'react'
import { fieldbookServer, type ConnectApp } from '@/lib/apps'
import { useLiveTopic, type LiveMsg } from '@/lib/live'
import { usePairing, useServerState } from '@/lib/queries'
import { Button } from '@/components/ui/button'
import { Segmented } from '@/components/ui/controls'
import { CopyButton, Panel, PanelHeader } from '@/components/ui/misc'
import { PairDevice } from '@/components/connect/PairDevice'

interface Arrived {
  name: string
  ip?: string
  app?: string
}

/** Connect → an app that pairs (Fieldbook): the server's name to type on the computer, where to type it, and pairing's
 * controls right there.  Making a token by hand is the second way, one click away. */
export function PairFirst({ app, onByHand }: { app: ConnectApp; onByHand: () => void }) {
  const { data: st } = useServerState()
  const { data: p } = usePairing()
  const address = st?.urls.addresses?.[0] ?? (st ? new URL(st.urls.openai).hostname : window.location.hostname)
  const name = st?.urls.hostname || ''
  const [hostKind, setHostKind] = useState<'name' | 'address'>('name')
  const host = hostKind === 'name' && name ? name : address
  const server = fieldbookServer({ host, openaiPort: st?.urls.openai_port ?? 8080 })
  const command = `fieldbook setup --server ${server}`

  // The tokens approved while this page is open, and the first request one of them makes: the computer is connected.
  const [approved, setApproved] = useState<string[]>([])
  const [arrived, setArrived] = useState<Arrived | null>(null)
  useEffect(() => {
    const now = (p?.requests ?? []).flatMap((r) => (r.state === 'approved' && r.approved ? [r.approved.name] : []))
    if (now.some((n) => !approved.includes(n))) setApproved((old) => [...new Set([...old, ...now])])
  }, [p, approved])
  useLiveTopic(
    'requests',
    (m: LiveMsg) => {
      if (m.snapshot || arrived) return
      const d = m.d as { type?: string; token?: string | null; status?: number; client_ip?: string; app?: string }
      if (d.type === 'request.end' && d.token && approved.includes(d.token) && (d.status ?? 500) < 400) {
        setArrived({ name: d.token, ip: d.client_ip, app: d.app })
      }
    },
    approved.length > 0,
  )

  return (
    <Panel className="max-w-3xl" data-testid="pair-first">
      <PanelHeader icon={<Laptop />} title={`Connect ${app.name} by pairing`} meta="its token goes straight to the computer" />
      <div className="grid gap-5 p-5">
        {app.about ? (
          <p className="text-[13px] text-muted">
            {app.about}{' '}
            {app.link ? (
              <a href={app.link.href} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer" className="link">
                {app.link.label}
              </a>
            ) : null}
          </p>
        ) : null}

        <section className="grid gap-2.5" aria-labelledby="pf-1">
          <h3 id="pf-1" className="flex items-center gap-2.5 text-[14px] font-medium">
            <span className="num flex size-6 items-center justify-center rounded-full border border-fg text-xs">1</span>
            On the computer you code on, type this server's name
          </h3>
          <div className="flex flex-wrap items-center gap-2">
            <code className="num rounded-md bg-sunken px-3 py-1.5 text-[15px]" data-testid="pair-server">
              {server}
            </code>
            <CopyButton value={server} label="Copy the server's name" toastText="Name copied" />
            {name && name !== address ? (
              <Segmented
                label="Name or address"
                size="sm"
                value={hostKind}
                onValueChange={setHostKind}
                options={[
                  { value: 'name', label: 'name' },
                  { value: 'address', label: 'address' },
                ]}
              />
            ) : null}
          </div>
          <p className="text-xs text-faint">
            {hostKind === 'name' && name
              ? 'The name needs mDNS (most Macs and Linux; Windows 10+). Where it does not answer, use the address.'
              : "With the address, the app may ask you to compare this server's HTTPS fingerprint once (HTTPS for apps, on this page's first step)."}
          </p>
          <ul className="grid gap-1.5 text-[13px]">
            <li>
              In VS Code's {app.name} panel: type it and click <span className="font-medium">Connect</span>, once pairing is open (below).
            </li>
            <li className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span>Or in a terminal:</span>
              <code className="num rounded-md bg-sunken px-2 py-1 text-[12.5px]">{command}</code>
              <CopyButton value={command} label="Copy the setup command" size="xs" toastText="Copied" />
            </li>
          </ul>
        </section>

        <section className="grid gap-2.5" aria-labelledby="pf-2">
          <h3 id="pf-2" className="flex items-center gap-2.5 text-[14px] font-medium">
            <span className="num flex size-6 items-center justify-center rounded-full border border-fg text-xs">2</span>
            Open pairing here, then approve the computer when it asks
          </h3>
          <PairDevice
            embedded
            intro="Open it before the computer asks: it stays open for ten minutes. The computer then shows a code; approve it here by typing the code's last four characters."
          />
        </section>

        {arrived ? (
          <div className="flex items-start gap-3 rounded-xl border border-answer/50 bg-answer-bg p-4" role="status" aria-live="polite" data-testid="pair-connected">
            <CheckCircle2 className="size-6 shrink-0 text-answer" aria-hidden />
            <p className="text-[14px]">
              <span className="font-semibold">Connected:</span> {arrived.app && arrived.app !== 'unknown' ? arrived.app : app.name}
              {arrived.ip ? (
                <>
                  {' '}
                  from <span className="num">{arrived.ip}</span>
                </>
              ) : null}
              , as <span className="font-medium">{arrived.name}</span>. Its first request worked.
            </p>
          </div>
        ) : approved.length ? (
          <p className="text-[13px] text-muted" role="status" aria-live="polite" data-testid="pair-awaiting">
            Approved as {approved.join(', ')}. This says Connected when its first request arrives.
          </p>
        ) : null}

        <div className="border-t border-line pt-4">
          <Button variant="link" size="sm" onClick={onByHand} data-testid="connect-by-hand">
            <KeyRound /> Make a token by hand instead
          </Button>
          <p className="mt-1 text-xs text-faint">For a computer that cannot pair, or if you prefer to paste the token yourself.</p>
        </div>
      </div>
    </Panel>
  )
}
