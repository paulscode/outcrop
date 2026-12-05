// Pairing a computer (Connect → Pair a device): the small rules the page follows, kept apart so they can be tested.
import type { PairRequest } from './types'

/** The characters a code is made of: 31 that cannot be confused (no 0 O 1 I L). */
export const CODE_ALPHABET = '23456789ABCDEFGHJKMNPQRSTUVWXYZ'

/** A code as typed: upper case, without spaces or dashes. */
export function normCode(s: string): string {
  return s.replace(/[\s-]/g, '').toUpperCase()
}

/** Whether four typed characters could be the end of a code (the server says whether they are). */
export function codeComplete(s: string): boolean {
  const c = normCode(s)
  return c.length === 4 && [...c].every((ch) => CODE_ALPHABET.includes(ch))
}

/** The code as the list shows it: the first half, and dots where the computer's screen has the rest. */
export function shownCode(r: Pick<PairRequest, 'code'>): string {
  return `${r.code}-····`
}

/** m:ss until a moment (0:00 once past). */
export function left(until: number | null | undefined, now: number): string {
  const s = Math.max(0, Math.round((until ?? 0) - now))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

export type Network = 'subnet' | 'address'

/** The network choices for a request: its LAN subnet first (the default) when it came from the LAN, then its address. */
export function networkOptions(r: Pick<PairRequest, 'subnet' | 'ip'>): Array<{ value: Network; label: string; hint: string }> {
  const out: Array<{ value: Network; label: string; hint: string }> = []
  if (r.subnet) out.push({ value: 'subnet', label: `This network (${r.subnet})`, hint: 'Works anywhere on your LAN, also when the computer gets another address.' })
  const v6 = r.ip.includes(':')
  const why = r.subnet ? 'For a computer whose address never changes.' : 'The request did not come straight from your LAN (a proxy, a tunnel or this server), so only its own address is offered.'
  out.push({
    value: 'address',
    label: `Only this address (${r.ip})`,
    hint: v6 ? `${why} An IPv6 address often changes by itself (privacy addresses): a computer whose address changes must pair again.` : why,
  })
  return out
}

/** What the approval asks about the name: free, or taken by an active token (offered as "replace" or another name). */
export function nameChoice(name: string, active: Set<string>): 'free' | 'taken' {
  return active.has(name.trim()) ? 'taken' : 'free'
}

/** Another name like `base` that no active token has: base-2, base-3 … */
export function freeName(base: string, active: Set<string>): string {
  if (!active.has(base)) return base
  for (let i = 2; i < 100; i++) {
    const n = `${base.slice(0, 60)}-${i}`
    if (!active.has(n)) return n
  }
  return `${base.slice(0, 55)}-${Date.now() % 10000}`
}

/** One thing a computer may ask for, in words. */
export function wantText(w: string): string {
  return w === 'web' ? 'web tools' : w === 'switch' ? "switching the server's model" : 'the model'
}

/** What the request asked for, in words. */
export function wantsText(wants: string[]): string {
  const words = wants.map(wantText)
  return words.length > 2 ? `${words.slice(0, -1).join(', ')} and ${words[words.length - 1]}` : words.join(' and ')
}

/** Each thing a computer may ask for, as the approval lists it: its label and what it allows. */
export function wantLabel(w: string): { label: string; hint: string } {
  if (w === 'web') return { label: 'Web tools', hint: 'lets its model search the web and read pages through this server: asks for your password' }
  if (w === 'switch')
    return {
      label: 'Switch the model',
      hint: 'lets it change the model for everyone, only when no answer runs and nobody else has used the server for 5 minutes (and only while Settings allows apps to)',
    }
  return { label: 'Ask the model', hint: 'chat, messages, responses, models' }
}

/** A fingerprint grouped for reading aloud and comparing: 4 pairs a group. */
export function groupedFingerprint(fp: string): string[] {
  const pairs = fp.split(':')
  const out: string[] = []
  for (let i = 0; i < pairs.length; i += 4) out.push(pairs.slice(i, i + 4).join(':'))
  return out
}
