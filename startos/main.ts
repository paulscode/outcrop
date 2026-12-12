import { followHardware } from './hardware'
import { i18n } from './i18n'
import { sdk } from './sdk'
import { bounded, mounts, portsByName, unanswered } from './utils'

const H = '/opt/outcrop/docker/health.py'

export const main = sdk.setupMain(async ({ effects }) => {
  // The names and addresses this server is reached at (its .local name, LAN addresses, any domain or onion), from the
  // console's interface: the console and the gateway accept only these in Host and Origin.  Re-runs main when they change.
  const host = await sdk.host.getOwn(effects, 'console').const()
  const iface = Object.values(host?.bindings ?? {})
    .flatMap((b) => Object.values(b.interfaces))
    .find((i) => i.id === 'console')
  const hosts = [
    ...new Set(
      iface?.addressInfo.nonLocal
        .format('hostname-info')
        .map((h) => h.hostname) ?? [],
    ),
  ]
  // the console's HTTPS port for every name its interface is published under (as for the API's HTTPS below), so
  // /health can tell an app where the console is on the name it asked under: "name=port,name=port"
  const consolePorts = portsByName(
    iface?.addressInfo.nonLocal
      .format('hostname-info')
      .filter((h) => h.ssl && !h.public) ?? [],
  )
  // the server's own .local name and private IP addresses among them (no domain, onion or public address): StartOS's
  // own interface is, by its convention, on port 443 of these, so /health can offer "Open StartOS" there (the SDK does
  // not give its address)
  const lanNames = [
    ...new Set(
      iface?.addressInfo.nonLocal
        .filter({ kind: ['mdns', 'ip'], visibility: 'private' })
        .format('hostname-info')
        .map((h) => h.hostname) ?? [],
    ),
  ]

  // HTTPS for apps: the port StartOS assigned to the API's HTTPS interface (it can change; main runs again when it
  // does), and StartOS's root CA, which signs what apps see there.  The gateway serves that root at
  // /v1/outcrop/ca.crt and lists the port in /health; without them it says to trust StartOS's root CA instead.
  const tlsHost = await sdk.host.getOwn(effects, 'api-tls').const()
  const tlsIface = Object.values(tlsHost?.bindings ?? {})
    .flatMap((b) => Object.values(b.interfaces))
    .find((i) => i.id === 'openai-tls')
  const tlsInfo =
    tlsIface?.addressInfo.nonLocal
      .format('hostname-info')
      .filter((h) => h.ssl && !h.public) ?? []
  const tlsPick =
    tlsInfo.find((h) => h.hostname.endsWith('.local')) ?? tlsInfo[0]
  const httpsPort = tlsPick ? String(tlsPick.port ?? 443) : ''
  // every name the HTTPS interface is published under, with its port (they can differ): a paired computer is given the
  // port for the name it paired under.  "name=port,name=port"; IPv6 addresses have colons, never = or a comma
  const httpsPorts = portsByName(tlsInfo)
  const rootCa = await sdk.getRootCa(effects).catch(() => '')

  const sub = sdk.SubContainer.of(
    effects,
    { imageId: 'main' },
    mounts(sdk),
    'outcrop',
  )

  // before anything starts: the hardware profile that fits, and what changed (a task, or a notification)
  await followHardware(effects, sub)

  // a check's answer comes from docker/health.py, which reads the supervisor and the services themselves
  const check =
    (which: 'console' | 'models' | 'engine' | 'web') =>
    async (signal: AbortSignal) => {
      const r = await sub.exec(['python3', H, which], { abort: signal })
      try {
        const a = JSON.parse(String(r.stdout)) as {
          result: 'success' | 'loading' | 'failure'
          message: string
        }
        return { result: a.result, message: a.message }
      } catch {
        return {
          result: 'failure' as const,
          message: `health.py ${which}: ${String(r.stderr).slice(0, 200)}`,
        }
      }
    }

  return sdk.Daemons.of(effects)
    .addOneshot('prepare', {
      subcontainer: sub,
      exec: {
        command: ['/opt/outcrop/docker/prepare.sh'],
        user: 'root',
        env: {
          OUTCROP_HOSTS: hosts.join(','),
          OUTCROP_HTTPS_PORT: httpsPort,
          OUTCROP_HTTPS_PORTS: httpsPorts,
          OUTCROP_CONSOLE_PORTS: consolePorts,
          OUTCROP_LAN_NAMES: lanNames.join(','),
          OUTCROP_ROOT_CA: rootCa,
        },
      },
      requires: [],
    })
    .addDaemon('supervisor', {
      subcontainer: sub,
      // root, to start each unit as the service user (lib/supervisor.py); the engine needs up to 120 s to stop
      exec: {
        command: ['/opt/outcrop/bin/outcrop-supervisor'],
        user: 'root',
        sigtermTimeout: 180_000,
      },
      ready: {
        display: i18n('Web console'),
        gracePeriod: 120_000,
        fn: bounded(check('console'), unanswered),
      },
      requires: ['prepare'],
    })
    .addHealthCheck('models', {
      ready: {
        display: i18n('Models'),
        fn: bounded(check('models'), unanswered),
      },
      requires: ['supervisor'],
    })
    .addHealthCheck('engine', {
      ready: {
        display: i18n('Engine'),
        fn: bounded(check('engine'), unanswered),
      },
      requires: ['supervisor'],
    })
    .addHealthCheck('web', {
      ready: {
        display: i18n('Web search'),
        fn: bounded(check('web'), unanswered),
      },
      requires: ['supervisor'],
    })
})
