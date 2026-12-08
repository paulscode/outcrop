import { CheckCircle2, KeyRound, Laptop } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { fieldbookServer, type ConnectApp } from '@/lib/apps'
import { useLiveTopic, type LiveMsg } from '@/lib/live'
import { useServerState } from '@/lib/queries'
import { Button } from '@/components/ui/button'
import { Segmented } from '@/components/ui/controls'
import { CopyButton, Panel } from '@/components/ui/misc'
import { PairRequests, PairWindow, usePairingControls, type Approved } from '@/components/connect/PairDevice'

interface Arrived {
  name: string
  ip?: string
  app?: string
}

/** A live request's end that says a token approved on this page works: its id is one of theirs (never its name, which
 * a replaced token shares) and it succeeded.  Else null. */
export function arrivedFrom(approved: Approved[], d: { type?: string; token_id?: string | null; status?: number; client_ip?: string; app?: string }): Arrived | null {
  if (d.type !== 'request.end' || !d.token_id || (d.status ?? 500) >= 400) return null
  const mine = approved.find((a) => a.id !== undefined && a.id === d.token_id)
  return mine ? { name: mine.name, ip: d.client_ip, app: d.app } : null
}

function StepHeading({ n, id, children }: { n: number; id: string; children: React.ReactNode }) {
  return (
    <h3 id={id} className="flex items-center gap-2.5 text-[14px] font-medium">
      <span className="num flex size-6 shrink-0 items-center justify-center rounded-full border border-fg text-xs">{n}</span>
      {children}
    </h3>
  )
}

/** Connect → an app that pairs (Fieldbook), in the order the person does it: open pairing here, type the server's name
 * on the computer, approve the computer here.  Making a token by hand is the second way, one click away. */
export function PairFirst({ app, onByHand }: { app: ConnectApp; onByHand: () => void }) {
  const { data: st } = useServerState()
  const c = usePairingControls()
  const address = st?.urls.addresses?.[0] ?? (st ? new URL(st.urls.openai).hostname : window.location.hostname)
  const name = st?.urls.hostname || ''
  const [hostKind, setHostKind] = useState<'name' | 'address'>('name')
  const host = hostKind === 'name' && name ? name : address
  const server = fieldbookServer({ host, openaiPort: st?.urls.openai_port ?? 8080 })
  const command = `fieldbook setup --server ${server}`

  // the step's heading takes the focus when the step opens, so a keyboard or screen reader starts at it
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    heading.current?.focus()
  }, [])

  // The tokens approved on this page (by their id), and the first request one of them makes: the computer is connected.
  const [approved, setApproved] = useState<Approved[]>([])
  const [arrived, setArrived] = useState<Arrived | null>(null)
  useLiveTopic(
    'requests',
    (m: LiveMsg) => {
      if (m.snapshot || arrived) return
      const got = arrivedFrom(approved, m.d as Parameters<typeof arrivedFrom>[1])
      if (got) setArrived(got)
    },
    approved.length > 0,
  )

  return (
    <Panel className="max-w-3xl" data-testid="pair-first" aria-labelledby="pf-title">
      <header className="flex min-h-11 items-center gap-2 border-b border-line px-4 py-2.5">
        <Laptop className="size-4 text-faint" aria-hidden />
        <h2 id="pf-title" ref={heading} tabIndex={-1} className="text-[13px] font-semibold tracking-tight text-fg outline-none">
          Connect {app.name} by pairing
        </h2>
        <div className="hidden min-w-0 truncate text-xs text-faint sm:block">its token goes straight to the computer</div>
      </header>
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

        <section className="grid gap-2.5" aria-labelledby="pf-1" data-testid="pair-step-open">
          <StepHeading n={1} id="pf-1">
            Open pairing here
          </StepHeading>
          <PairWindow c={c} intro="It stays open for ten minutes, until one computer is approved (or several, if you tick the box)." />
        </section>

        <section className="grid gap-2.5" aria-labelledby="pf-2" data-testid="pair-step-type">
          <StepHeading n={2} id="pf-2">
            On the computer you code on, type this server's name
          </StepHeading>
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
              In VS Code's {app.name} panel: type it and click <span className="font-medium">Connect</span>.
            </li>
            <li className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span>Or in a terminal:</span>
              <code className="num rounded-md bg-sunken px-2 py-1 text-[12.5px]">{command}</code>
              <CopyButton value={command} label="Copy the setup command" size="xs" toastText="Copied" />
            </li>
          </ul>
        </section>

        <section className="grid gap-2.5" aria-labelledby="pf-3" data-testid="pair-step-approve">
          <StepHeading n={3} id="pf-3">
            Approve the computer here when it asks
          </StepHeading>
          <p className="text-[13px] text-muted">
            It shows a code. Click <span className="font-medium">Approve…</span>, then type the code's last four characters.
          </p>
          <div className="grid gap-2" data-testid="pair-requests">
            <PairRequests
              c={c}
              onApproved={(a) => setApproved((old) => [...old.filter((x) => x.id !== a.id), a])}
              idle="Its request shows here once pairing is open and the computer asks."
            />
          </div>
        </section>

        {/* one region, always there: its text changes from nothing to approved to Connected */}
        <div role="status" aria-live="polite" aria-atomic="true" data-testid="pair-status">
          {arrived ? (
            <div className="flex items-start gap-3 rounded-xl border border-answer/50 bg-answer-bg p-4" data-testid="pair-connected">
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
            <p className="text-[13px] text-muted" data-testid="pair-awaiting">
              Approved as {approved.map((a) => a.name).join(', ')}. This says Connected when its first request arrives.
            </p>
          ) : null}
        </div>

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
