import type { healthFns } from '@start9labs/start-sdk'
import { i18n } from './i18n'

// Ports inside the container (the gateway and the console; presets.json is set to these by docker/prepare.sh)
export const apiPort = 8080 //        OpenAI and Anthropic APIs, raw TCP: LAN clients' real addresses
export const ollamaPort = 11434 //    Ollama API, raw TCP
export const apiTlsPort = 8443 //     the same API behind StartOS's HTTPS proxy
export const consolePort = 8800 //    the web console behind StartOS's HTTPS proxy

// the task startos/hardware.ts creates when a bigger hardware profile fits; the Update hardware settings action clears it
export const HARDWARE_TASK = 'hardware-profile'
// the task to take presets an update of Outcrop added to this machine's profile (startos/hardware.ts)
export const NEW_PRESETS_TASK = 'new-presets'

export const mounts = (sdk: typeof import('./sdk').sdk) =>
  sdk.Mounts.of()
    .mountVolume({
      volume: sdk.volumes.main,
      subpath: null,
      mountpoint: '/data',
      readonly: false,
    })
    // the models and the prepared packs: hundreds of GB that a backup leaves out (they are downloaded again).  Beside the
    // data volume, never inside it: a mount inside another volume's mountpoint shows through in that volume's own folder,
    // and with StartOS's shared, recursive bind mounts each new subcontainer then doubled them (0.1.0.0: after about 16
    // subcontainers, a start failed with "move_mount: No space left on device").  $OUTCROP_HOME/models and data are links
    // to these (docker/prepare.sh).
    .mountVolume({
      volume: sdk.volumes.models,
      subpath: 'models',
      mountpoint: '/mnt/models',
      readonly: false,
    })
    .mountVolume({
      volume: sdk.volumes.models,
      subpath: 'data',
      mountpoint: '/mnt/data',
      readonly: false,
    })

// ---- Bounded health checks ----

type Result = healthFns.HealthCheckResult

/**
 * How long one run of a health check may take before it is treated as
 * unanswered. All four checks are quick: each is one run of
 * docker/health.py in the subcontainer, which reads the supervisor over its
 * socket, the console's port (3 s timeout), Strata's /health (3 s) or the
 * page fetcher and SearXNG (5 s each), and the units' journal files. A
 * healthy run takes well under a second, and `exec` kills one that runs for
 * 30 s, so one minute is twice the longest a run can take once it has
 * started; it runs out only when a call is not coming back (or a run was
 * killed at 30 s, and that run's answer is still reported on the next call,
 * below). It is not a limit on Outcrop: nothing is killed.
 */
export const CHECK_TIMEOUT_MS = 60_000

/**
 * How many runs in a row may go unanswered while the check keeps showing its
 * last real result. Anything but `success` pauses every daemon that
 * `requires` the check, so one slow answer must not stop them; a check
 * that stays unanswered must still say so.
 */
export const STALE_REPEATS = 2

/**
 * Wrap a health check's `fn` so a run that never returns cannot wedge it.
 *
 * Why this exists: start-sdk's `HealthDaemon.runHealthCheckLoop` awaits `fn()`
 * with no limit and only looks at its abort signal once `fn()` returns. When a
 * service stops, `Daemons` terms entries in reverse dependency order (`_term`,
 * and `stopEntries` when it reconciles), every check before the daemon it
 * requires, and each term waits for that loop to end. So one `fn()` that
 * never returns freezes its check at "Starting" for the life of the service,
 * and later blocks every stop, update and restart before the supervisor is
 * ever signalled. In Bitcoin Knots (BLAKE2b) Companion that left the node
 * running while an update sat at "Installing 80%" and the OS Restart hung
 * (knots-blake2b-startos#4). Every check here runs docker/health.py in the
 * subcontainer, and `SubContainer.exec`'s 30 s timeout is armed only after it
 * has waited, without a limit, for its file mounts to sync.
 *
 * At most one run is outstanding. If the previous one is still pending when
 * the check fires again, this waits on that run again rather than starting
 * another, so a call that never returns costs one pending promise, not one
 * per run. A run that finishes after it was given up on keeps its result for
 * the next call, which returns it rather than starting over, so a check that
 * always takes a little longer than the bound still reports.
 */
export function bounded(
  fn: (signal: AbortSignal) => Result | Promise<Result>,
  onTimeout: () => Result,
  ms: number = CHECK_TIMEOUT_MS,
): (signal: AbortSignal) => Promise<Result> {
  let inFlight: Promise<Result> | null = null
  let abandoned: Promise<Result> | null = null
  let late: Result | null = null
  let last: Result | null = null
  let misses = 0

  // `signal` (start-sdk 5) aborts when the check stops. A run started by an earlier call keeps that call's signal; they
  // all end with the same check.
  return async (signal: AbortSignal) => {
    if (!inFlight && late) {
      const res = late
      late = null
      misses = 0
      last = res
      return res
    }
    if (!inFlight) {
      const run = Promise.resolve()
        .then(() => fn(signal))
        .finally(() => {
          if (inFlight === run) inFlight = null
        })
      inFlight = run
      run.then(
        (res) => {
          if (abandoned === run) late = res
        },
        () => {},
      )
    }

    let timer: ReturnType<typeof setTimeout> | undefined
    const timedOut = new Promise<null>((resolve) => {
      timer = setTimeout(() => resolve(null), ms)
    })
    const current = inFlight
    try {
      // The race also handles the run, so if it is abandoned here and rejects
      // later there is no unhandled rejection to take down the runtime.
      const res = await Promise.race([current, timedOut])
      if (res !== null) {
        // Answered here, so it is not kept for the next call as well.
        if (abandoned === current) abandoned = late = null
        misses = 0
        last = res
        return res
      }
    } catch (e) {
      // A thrown fn is the SDK's to report, exactly as before.
      misses = 0
      last = null
      throw e
    } finally {
      clearTimeout(timer)
    }

    abandoned = current
    misses += 1
    console.warn(
      `health check run unanswered after ${ms / 1000}s (${misses} in a row)`,
    )
    if (last && misses <= STALE_REPEATS) return last
    return onTimeout()
  }
}

// What a health check shows when a run of it has not finished in time:
// starting (with SDK 4's spinner, not the waiting clock), never failure, so a
// slow answer does not read as a fault. The check shows its result again once
// that run finishes.
export const unanswered = (): Result => ({
  result: 'starting',
  message: i18n('This check has not finished after one minute'),
})

// An interface's port for each name it is published under, for docker/prepare.sh:
// "name=port,name=port" (a missing port is 443; of two entries for a name, the
// last). IPv6 addresses have colons, never = or a comma.
export const portsByName = (
  info: readonly { hostname: string; port?: number | null }[],
): string =>
  [...new Map(info.map((h) => [h.hostname, h.port ?? 443])).entries()]
    .map(([h, p]) => `${h}=${p}`)
    .join(',')
