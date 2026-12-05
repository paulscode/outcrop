import { VersionInfo } from '@start9labs/start-sdk'

// Prepared, not released: versions/index.ts still has 0.1.0:4 as current.  Making this the release is adding it there
// (current: v_0_1_0_5, and v_0_1_0_4 to `other`), with whatever else the release carries in its notes.
export const v_0_1_0_5 = VersionInfo.of({
  version: '0.1.0:5',
  releaseNotes: {
    en_US:
      'The model as a choice. The dense model has its own name, qwen3.8-27b, and the server says which model runs ' +
      '(/health and the status give it as running_model; their model stays qwen3.8-flash-next, the server’s own ' +
      'name). A request for qwen3.8-flash-next, or for a name the server does not know, gets whatever runs, as ' +
      'before. A request that names the other model of a two-card server gets a 409 (model_not_loaded) instead of ' +
      'an answer from the wrong model: while a Flash-Next preset runs, qwen3.8-27b, qwen3.8-27b:dense and ' +
      'qwen3.8-flash-next:dense; while the dense model runs, every Flash-Next preset’s name (qwen3.8-flash-next:speed, ' +
      ':balanced, :quality and the million-token ones). An app that saved one of those names should use ' +
      'qwen3.8-flash-next. A request never switches the model.\n\n' +
      'Apps may switch the model, if you allow it. Configure has Apps may switch the model (off by default): when on, ' +
      'an app whose token has the new switch scope (a pairing can ask for it, and you see it and can leave it out ' +
      'when you approve) may switch the model, and only when no answer is running and nobody else has used the ' +
      'server in the last 5 minutes. It never stops anyone’s answer.\n\n' +
      'Configure also has Model at start, the preset Outcrop runs when it starts; an app’s switch lasts until the ' +
      'next start.\n\n' +
      'For apps: /v1/models lists what runs, and the other presets beside it; the status describes every preset ' +
      '(its model, whether it can run, how fast it was), the switch in progress and the last one, and what a ' +
      'conversation kept ready takes of the engine’s memory.\n\n' +
      'If you go back to 0.1.0:4: a token given the switch scope keeps working, but its scopes cannot be edited ' +
      'there (that version does not know the scope); revoke it and make another instead.',
  },
  migrations: {
    // Nothing to migrate: the database gains a table for apps' requests to switch (console/outcrop/common/migrations,
    // applied at start), presets.json's settings may gain app_switch (off when missing).  0.1.0:4 ignores both; its
    // preset editor names app_switch as a setting it does not know until the setting is removed from the file, and
    // editing the scopes of a token that has switch fails there (its console and `outcrop token` do not know the
    // scope); such a token otherwise works as before.
    up: async ({ effects }) => {},
    down: async ({ effects }) => {},
  },
})
