import { VersionInfo } from '@start9labs/start-sdk'

export const v_0_2_2_0 = VersionInfo.of({
  version: '0.2.2:0',
  releaseNotes: {
    en_US:
      'Connect: choosing Fieldbook now leads with pairing, in the order you do it: open pairing, type this server’s ' +
      'name in Fieldbook’s panel (or its setup), and approve the computer on the same page. The page says Connected ' +
      'once that computer’s first request works. Make a token by hand instead is the token page as before.\n\n' +
      'Pair a device: screen readers now hear when pairing opens, is about to close, and closes, instead of the ' +
      'countdown. Going back on the Connect page (its Back, or the browser’s) and choosing another app now starts afresh ' +
      'instead of keeping the previous token.',
  },
  migrations: {
    // Nothing to migrate: no database change, no new setting, nothing in the package's behaviour beyond the web console.
    // The gateway's pairing view for the console gains the approved token's id (an id, not a secret), which an older
    // console ignores, so going back to 0.2.1:0 changes nothing either.
    up: async ({ effects }) => {},
    down: async ({ effects }) => {},
  },
})
