import { VersionInfo } from '@start9labs/start-sdk'

export const v_0_1_0_4 = VersionInfo.of({
  version: '0.1.0:4',
  releaseNotes: {
    en_US:
      'A dense model for two-card servers: the dense preset runs Qwen3.8-27B at Q8_0 on both cards through llama.cpp, ' +
      'with drafts that about double its speed (18 to 28 tokens a second) and its full 262K context, using almost no ' +
      'system RAM. It downloads with the other packs (about 32 GB more). The Overview shows it as it works: both ' +
      'cards together, each step of the drafts, and how deep the conversation is.\n\n' +
      'Configure has Dense model: conversations at once (one with drafts, or four without).\n\n' +
      'A two-card server set up before this version gets the dense preset with the action Update hardware settings.',
  },
  migrations: {
    // Nothing to migrate: the dense preset arrives with the two-card profiles' newest settings (Update hardware
    // settings); 0.1.0:3 has no llama-server and refuses that preset, the others run as before.
    up: async ({ effects }) => {},
    down: async ({ effects }) => {},
  },
})
