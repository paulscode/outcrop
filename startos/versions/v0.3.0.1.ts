import { VersionInfo } from '@start9labs/start-sdk'

export const v_0_3_0_1 = VersionInfo.of({
  version: '0.3.0:1',
  releaseNotes: {
    en_US:
      'Fixes. Tokens: choosing On a date… for when a token expires now shows the date to pick (before, no date could be ' +
      'set, and saving an edit that way made the token never expire), and a date in the past says so instead of an ' +
      'internal error. An imported token with characters other than plain ASCII is refused, since it could never sign ' +
      'in. Telegram alerts name this server and link to its console as StartOS publishes them, instead of the ' +
      'container’s ID. Switching to a preset whose model is not downloaded says the model is downloading, and the ' +
      'command palette sends such a switch to the Presets page even before it knows which models are there. The ' +
      'preset editor says why presets.json could not be read, and shows the program each preset runs (llama.cpp’s ' +
      'server or DeepSeek’s engine, not only Strata). outcrop auth open says what is wrong with a mistyped duration ' +
      'instead of a traceback.\n\n' +
      'Texts: the Model at start setting names deepseek on a GB10, and the docs have the measured speeds, Models to ' +
      'keep’s names and when a new profile’s models download.\n\n' +
      'Nothing to migrate; going back to 0.3.0:0 changes nothing.',
  },
  migrations: {
    // Nothing to migrate: no stored data or setting changes.  Going back to 0.3.0:0 changes nothing either.
    up: async ({ effects }) => {},
    down: async ({ effects }) => {},
  },
})
