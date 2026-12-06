import { VersionInfo } from '@start9labs/start-sdk'

export const v_0_2_1_0 = VersionInfo.of({
  version: '0.2.1:0',
  releaseNotes: {
    en_US:
      'The Overview shows the work as it happens. While a prompt is read: its size from the first second, how far it ' +
      'is in chunks, how fast this server reads (learned from its own requests), and about how long is left; the ' +
      'seconds now count steadily. Afterwards, what reading it took and what the conversation cache saved ("27,169 were ' +
      'already in memory, saved about 85 s").\n\n' +
      'Live words: the answer appears on the Overview as it is written, its thinking first. The console’s own chats ' +
      'always show; an app shows only its name unless you turn on Show its words live for its token (Access, it asks ' +
      'for your password again; nothing is kept).\n\n' +
      'On every page: an indicator in the header with a short view of what the server is doing, the tab’s title says ' +
      'it too, the figures grey out while the connection is lost and a notice says what ended meanwhile. In Settings → ' +
      'Alerts, this browser can notify you when a switch finishes or a long answer ends.',
  },
  migrations: {
    // Nothing to migrate.  The database gains tokens.live_words (console/outcrop/common/migrations 0005, applied at start,
    // off for every token).  Going back to 0.2.0:0: that version applies no migration past its own, reads tokens with
    // SELECT * into the fields it knows and writes them by column name, so the column is ignored and new tokens get its
    // default (off); no app's words are sent there.
    up: async ({ effects }) => {},
    down: async ({ effects }) => {},
  },
})
