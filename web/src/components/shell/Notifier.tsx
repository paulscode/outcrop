// Notifies (when turned on in this browser, while the tab is hidden): a switch that finished, failed, became a model
// download or found no room for one, and an answer that took more than 2 minutes and has ended (lib/notify.ts).

import { useEffect, useRef } from 'react'
import { riverStore, switchStore } from '@/lib/live'
import { LONG_ANSWER_S, notify } from '@/lib/notify'
import { isGenerating } from '@/lib/requests'
import { useStore } from '@/lib/store'
import { dur } from '@/lib/format'

export function Notifier() {
  const sw = useStore(switchStore)
  const prev = useRef<string | null>(null)
  useEffect(() => {
    if (!sw) return
    const key = `${sw.id}:${sw.status}`
    const was = prev.current
    prev.current = key
    if (was === null || was === key || !was.startsWith(`${sw.id}:`)) return        // only a change seen happening
    if (sw.status === 'done') notify('switch', `Switched to ${sw.to}`, `Outcrop is ready on ${sw.to}.`, `switch-${sw.id}`)
    else if (sw.status === 'failed') notify('switch', `The switch to ${sw.to} did not finish`, sw.error ?? 'See the Presets page.', `switch-${sw.id}`)
    // its model was not on the disk: the switch became a download (it is made when the download ends), or no room
    else if (sw.status === 'downloading')
      notify('switch', `Downloading ${sw.to}'s model`, 'Outcrop switches to it when the download ends (the Presets page shows it).', `switch-${sw.id}`)
    else if (sw.status === 'refused') notify('switch', `No room for ${sw.to}'s model`, sw.error ?? 'See the Presets page.', `switch-${sw.id}`)
  }, [sw])

  const river = useStore(riverStore)
  const told = useRef(new Set<string>())
  const seenAt = useRef(Date.now() / 1000)
  useEffect(() => {
    for (const f of river.recent.slice(0, 10)) {
      if (told.current.has(f.rid) || !isGenerating(f) || !f.ended_at || f.ended_at < seenAt.current - 5) continue
      told.current.add(f.rid)
      const took = f.ended_at - f.started_at
      if (took >= LONG_ANSWER_S && (f.output_tokens ?? 0) > 0) {
        notify('long', `An answer for ${f.app ?? 'an app'} is done`, `It took ${dur(took)}.`, `answer-${f.rid}`)
      }
    }
  }, [river])
  return null
}
