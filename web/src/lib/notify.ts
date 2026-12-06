// Browser notifications (internal plan §3.3, D4): a switch that finished or failed, and an answer that took more than
// 2 minutes and has ended.  Off until turned on in Settings → Alerts, chosen per browser (localStorage: notifications
// belong to a device, not to the server), and shown only while the console's tab is hidden.

import { useSyncExternalStore } from 'react'

export type NotifyKind = 'switch' | 'long'
const KEY: Record<NotifyKind, string> = { switch: 'outcrop.notify.switch', long: 'outcrop.notify.long' }
export const LONG_ANSWER_S = 120

const subs = new Set<() => void>()
const emit = () => subs.forEach((f) => f())

export function notifyOn(kind: NotifyKind): boolean {
  try {
    return localStorage.getItem(KEY[kind]) === '1'
  } catch {
    return false
  }
}

/** Turn one on (asking the browser's permission) or off.  Resolves to whether it is on. */
export async function setNotify(kind: NotifyKind, on: boolean): Promise<boolean> {
  if (on) {
    if (typeof Notification === 'undefined') return false
    const perm = Notification.permission === 'default' ? await Notification.requestPermission() : Notification.permission
    if (perm !== 'granted') return false
  }
  try {
    if (on) localStorage.setItem(KEY[kind], '1')
    else localStorage.removeItem(KEY[kind])
  } catch {
    return false
  }
  emit()
  return on
}

export function useNotifyOn(kind: NotifyKind): boolean {
  return useSyncExternalStore((f) => (subs.add(f), () => subs.delete(f)), () => notifyOn(kind), () => false)
}

/** Whether the browser can show them at all, and whether it was told not to. */
export function notifyBlocked(): 'unsupported' | 'denied' | null {
  if (typeof Notification === 'undefined') return 'unsupported'
  return Notification.permission === 'denied' ? 'denied' : null
}

/** Show one, if it is on, allowed, and the tab is hidden (pure enough: the browser decides the rest). */
export function notify(kind: NotifyKind, title: string, body: string, tag: string): void {
  if (!notifyOn(kind) || typeof Notification === 'undefined' || Notification.permission !== 'granted') return
  if (typeof document !== 'undefined' && !document.hidden) return
  try {
    new Notification(title, { body, tag, silent: false })
  } catch {
    // a browser that only notifies from a service worker: nothing to do here
  }
}
