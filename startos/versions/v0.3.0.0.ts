import { VersionInfo } from '@start9labs/start-sdk'
import { sdk } from '../sdk'
import { mounts } from '../utils'

export const v_0_3_0_0 = VersionInfo.of({
  version: '0.3.0:0',
  releaseNotes: {
    en_US:
      'Requires StartOS 0.4.3 or later. Servers on an older StartOS cannot install or update to this version: update ' +
      'StartOS first.\n\n' +
      'New models. On the M6000 servers, qwen4 runs Qwen4-35B-A3B (a 33 GB download): it writes faster and reaches a ' +
      'correct answer sooner, and reads long prompts more slowly; 131,072 tokens on one card, 262,144 on two. On the ' +
      'GB10, deepseek runs DeepSeek-V4.1-Flash (a 242 GB download), a bigger model for careful work, slower than the ' +
      'Flash-Next presets. A server set up before this version gets a task to add them with Update ' +
      'hardware settings; their models download when you first switch to them (with Every model, once they are ' +
      'added).\n\n' +
      'Models to keep has three choices, and a new default. As they are chosen (the default): the first start ' +
      'downloads the boot preset’s model, and switching to another preset in the console downloads its model first ' +
      'while the one that runs keeps answering, then switches; every model downloaded stays. Only the model that runs: ' +
      'the least disk. Every model: all of them, now in the background once the boot preset’s is ready (before, ' +
      'all of them before the first start), and only as many as the disk holds. A server that kept every pack ' +
      'without choosing it keeps the ones it has (nothing is deleted), and new ones download when first chosen; ' +
      'one where Every model was chosen in Configure stays on it. Only the boot preset’s is now called Only the ' +
      'model that runs. The ' +
      'console’s Presets page shows a model that is not downloaded, the download with its progress and Stop, and ' +
      'Remove model when a download does not fit. Schedules, Telegram and apps never start a download: their switch ' +
      'to such a preset is refused.\n\n' +
      'Faster on the M6000: llama.cpp’s matrix-vector step tuned for Maxwell, so the dense preset answers about a ' +
      'quarter faster (22 to 35 tokens a second on two cards).\n\n' +
      'If you go back to 0.2.2:0: the qwen4 and deepseek presets are removed from the presets, and a boot preset that ' +
      'was one of them becomes the profile’s default. Only the model that runs becomes Only the boot preset’s, and ' +
      'the Qwen4 and DeepSeek models are deleted (0.2.2:0 cannot run them); otherwise they stay on the disk. As they ' +
      'are chosen, and Every model, become Every pack when the disk holds the packs still missing (0.2.2:0 downloads them before it ' +
      'starts), else Only the boot preset’s, and then 0.2.2:0 deletes the other Flash-Next packs.',
  },
  migrations: {
    // Up: nothing to migrate.  Models to keep's old value "boot" reads as "one" (lib/strata_presets.py, profiles.py);
    // unset now means lazy, which deletes nothing.  A presets.json from before this version has no presets_offered,
    // so the start's check offers the presets the profile gained (qwen4, deepseek) in a task until Update hardware
    // settings adds them.
    up: async ({ effects }) => {},
    // Down to 0.2.x: docker/downgrade.py makes presets.json and the boot preset what 0.2.x can run (see its header).
    down: async ({ effects }) => {
      await sdk.SubContainer.withTemp(
        effects,
        { imageId: 'main' },
        mounts(sdk),
        'downgrade',
        async (sub) => {
          const r = await sub.exec(
            [
              '/opt/outcrop/venv/bin/python',
              '/opt/outcrop/docker/downgrade.py',
            ],
            { user: 'outcrop', env: { OUTCROP_HOME: '/data' } },
          )
          if (r.exitCode !== 0) {
            throw new Error(
              `Preparing the settings for 0.2.x failed: ${String(r.stderr).trim() || 'unknown reason'}`,
            )
          }
          console.info(`downgrade: ${String(r.stdout).trim()}`)
        },
      )
    },
  },
})
