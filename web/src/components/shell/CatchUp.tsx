// When the live connection comes back after being lost (internal plan §3.6): one notice of what ended meanwhile, read
// from the request log since the drop (on the server's clock) and the switch the console reports.

import { useEffect, useRef } from 'react'
import { toast } from 'sonner'
import { api } from '@/lib/api'
import { catchUpWords, type MissedRow } from '@/lib/catchup'
import { useServerOffset } from '@/lib/clock'
import { useLost } from '@/lib/figures'
import { switchStore, useConnStatus } from '@/lib/live'

export function CatchUp() {
  const { lost, since } = useLost()
  const status = useConnStatus()
  const offset = useServerOffset()
  const drop = useRef<number | null>(null)
  useEffect(() => {
    if (lost && since !== null && drop.current === null) drop.current = since - offset - 5
  }, [lost, since, offset])
  useEffect(() => {
    if (status !== 'open' || drop.current === null) return
    const from = drop.current
    drop.current = null
    // a moment for the switch topic's snapshot to arrive after the reconnect
    const id = setTimeout(() => {
      api
        .get<MissedRow[]>(`/api/requests?since=${from}&limit=500`)
        .then((rows) => {
          const msg = catchUpWords(rows, switchStore.get(), from)
          if (msg) toast(msg)
        })
        .catch(() => {})
    }, 1500)
    return () => clearTimeout(id)
  }, [status])
  return null
}
