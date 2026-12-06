import { VersionInfo } from '@start9labs/start-sdk'

export const v_0_2_0_0 = VersionInfo.of({
  version: '0.2.0:0',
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
      'Pairing and HTTPS for apps. The console’s Connect page has Pair a device: a computer asks for a token ' +
      '(Fieldbook’s setup does), and you approve it there by typing the last four characters of its code, seeing ' +
      'what it may do, from where and until when. Apps on the API’s HTTPS interface can fetch StartOS’s root CA ' +
      'from Outcrop (/v1/outcrop/ca.crt); the Connect page shows its fingerprint. Connect also has Fieldbook and ' +
      'DeepSeek Harness.\n\n' +
      'For apps: a status endpoint (/v1/outcrop/status) describes every preset (its model, whether it can run, how ' +
      'fast it was), the queue, the switch in progress and the last one, and what a conversation kept ready takes ' +
      'of the engine’s memory; /v1/models lists what runs and the other presets beside it; a token can revoke ' +
      'itself; /health says where the web console and StartOS are.\n\n' +
      'On servers with 64 GB of RAM, speed keeps three long conversations ready instead of two (an 8 GiB ' +
      'conversation cache, measured at the same speed). A server set up before this version gets it with the ' +
      'action Update hardware settings.\n\n' +
      'Also: a switch to a preset that cannot start now gives up, and runs the preset from before again, in about ' +
      'a minute instead of two and a half. The gateway drops the billing line Claude Code puts at the top of its ' +
      'system prompt, which changes every session, so the rest of a long prompt is reused. A client on the plain ' +
      'API ports that goes away for about two minutes has its request cancelled, so the server is free for others. ' +
      'The Access page lists refused requests by address (an IPv6 /64 as one). Updated: lxml-html-clean 0.4.7 ' +
      '(CVE-2026-141555) and filelock 4.3.3.\n\n' +
      'If you go back to 0.1.0:4: a token given the switch scope keeps working, but its scopes cannot be edited ' +
      'there (that version does not know the scope); revoke it and make another instead. If Apps may switch the ' +
      'model was ever set, 0.1.0:4’s preset editor refuses to save until app_switch is removed from the settings ' +
      'in the presets file.',
  },
  migrations: {
    // Nothing to migrate.  The database gains a column and an index (requests.client_key, written with new rows; older
    // rows count under their address) and a table for apps' requests to switch (console/outcrop/common/migrations 0003
    // and 0004, applied at start).  presets.json's settings may gain app_switch (off when missing), and Model at start
    // writes the boot preset to the state file `outcrop default` writes.  Speed's 8 GiB cache on the 64 GB profiles
    // comes only with Update hardware settings, as 0.1.0:4's dense preset did (the notes say so).
    // Going back: 0.1.0:4 applies no migration past its own (PRAGMA user_version stays 4), writes the request log by
    // column name and ignores the new column and table; its settings() keeps only the settings it knows.  Its preset
    // editor names app_switch as a setting it does not know until the setting is removed from the file, and editing
    // the scopes of a token that has switch fails there (its console and `outcrop token` do not know the scope); such
    // a token otherwise works as before.  Speed's own --conversation-cache-mib 8192 then follows the profile's 4096 on
    // the command line, and Strata takes the later one.  Back up again, the rows 0.1.0:4 wrote have no client_key.
    up: async ({ effects }) => {},
    down: async ({ effects }) => {},
  },
})
