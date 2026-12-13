import { applyConsolePassword } from '../consolePassword'
import { storeJson } from '../fileModels/store.json'
import { i18n } from '../i18n'
import { sdk } from '../sdk'
import {
  applySettings,
  readPresets,
  readSettings,
  RESTARTS,
  Settings,
} from '../settings'

const { InputSpec, Value } = sdk

// before the first start there are no presets yet: Model at start offers only this, and changes nothing
const FIRST_START = 'first-start'

export const inputSpec = InputSpec.of({
  consolePassword: Value.text({
    name: i18n('Console password'),
    description: i18n(
      'The password to sign in to the web console. "Console password" under Actions shows it for copying; set your own here or generate one. At least 16 characters, and hard to guess.',
    ),
    required: true,
    default: { charset: 'a-z,A-Z,0-9', len: 24 },
    masked: true,
    generate: { charset: 'a-z,A-Z,0-9', len: 24 },
  }),
  // The settings for every preset: the same as the console's Settings page ("Answers and memory") and `outcrop setting`.
  // Each says in plain words what it trades; the recommended choice is the default.
  exactAnswers: Value.select({
    name: i18n('Exact answers'),
    description: i18n(
      'To save time, the engine leaves out the smallest contributions to each word when they would have to be fetched from RAM or the disk. In our tests this changed how answers were worded, more often than not, but not how many were right. On computes every word in full, exactly as the model would, and answers come more slowly when the machine reads from its disk: measured 3 to 6% slower with 32 GB of RAM, and about 1% with plenty of RAM.',
    ),
    footnote: i18n(
      'Off is faster, and is what we recommend. On gives exactly what the full model would write, more slowly. Changing it restarts Outcrop (a few minutes).',
    ),
    default: 'off',
    values: {
      off: i18n('Off: faster (recommended)'),
      on: i18n('On: slower, every answer computed in full'),
    },
  }),
  context: Value.select({
    name: i18n('Longest conversation'),
    description: i18n(
      'How much one conversation can hold: the chat so far, or a document and the questions about it. The memory for it is set aside in advance, so a shorter limit leaves more memory for the model itself, which makes a machine with little memory faster. The presets for a million tokens keep their own length.',
    ),
    footnote: i18n(
      'Keep the hardware profile’s choice unless you need longer conversations, or want a little more speed on a 32 GB machine. Changing it restarts Outcrop (a few minutes).',
    ),
    default: 'profile',
    values: {
      profile: i18n('As the hardware profile sets it (recommended)'),
      '131072': i18n('131,072 tokens (about 100,000 words)'),
      '262144': i18n('262,144 tokens (about 200,000 words)'),
    },
  }),
  denseSlots: Value.select({
    name: i18n('Dense model: conversations at once'),
    description: i18n(
      'Only for the dense preset of a two-card server (Qwen3.8-27B). One conversation at a time uses drafts, which about double its speed (22 to 35 tokens a second). Four at once answer about 33 tokens a second together, 9 each, each with up to 32,768 tokens of context: drafts slow down with several at once, so they are off.',
    ),
    footnote: i18n(
      'Keep one at a time unless several people or apps use the dense preset at once. Changing it restarts Outcrop (a few minutes).',
    ),
    default: '1',
    values: {
      '1': i18n(
        'One at a time, with drafts: the fastest answers (recommended)',
      ),
      '4': i18n('Four at once, without drafts: more answers in total'),
    },
  }),
  packs: Value.select({
    name: i18n('Models to keep'),
    description: i18n(
      'Each preset runs a model: 80 to 110 GB for Flash-Next’s, about 33 GB for Qwen4’s, about 242 GB for DeepSeek’s. As they are chosen (the default): the first start downloads the boot preset’s model, and switching to another preset in the console downloads its model first, while the one that runs keeps answering, then switches; every model downloaded stays, so switching back is quick, and a download that does not fit is refused, naming the kept models you could remove. Only the model that runs: the least disk; a switch downloads the new model and deletes the old one (when the disk cannot hold both, nothing answers until the download ends), and the preset switched to becomes the Model at start. Every model: all of them download in the background after the boot preset starts, as far as the disk holds them, and again when an update or new hardware adds a preset.',
    ),
    footnote: i18n(
      'As they are chosen suits most servers. A change takes effect when Outcrop starts next: it restarts now.',
    ),
    default: 'lazy',
    values: {
      lazy: i18n('Each model as it is first chosen, then kept (recommended)'),
      one: i18n('Only the model that runs: the least disk'),
      all: i18n('Every model of the hardware profile, in advance'),
    },
  }),
  // the boot preset: the same as the console's Presets page and `outcrop default`
  bootPreset: Value.dynamicSelect(async ({ effects }) => {
    // a failure to read them leaves the choice as before the first start (it then changes nothing), not the form broken
    const presets = await readPresets(effects).catch(
      () => ({}) as Record<string, string>,
    )
    const names = Object.keys(presets)
    return {
      name: i18n('Model at start'),
      description: i18n(
        'The preset Outcrop runs when it starts, and so its model: a Flash-Next preset (speed, balanced, quality); on an M6000 server qwen4, Qwen4-35B-A3B, which writes faster and reaches a correct answer sooner but reads long prompts more slowly; on a two-card server the dense model, Qwen3.8-27B, which is steadier on open-ended work and slower at every step; or on a GB10 deepseek, DeepSeek-V4.1-Flash, a bigger model for careful work, slower than quality. The console switches presets at any time; an app allowed to switch (below) does too, but the next start runs this one again.',
      ),
      footnote: i18n(
        'It takes effect when Outcrop starts next; nothing restarts now. If its model is not on the disk, the next start downloads it first.',
      ),
      default: names[0] ?? FIRST_START,
      values:
        names.length > 0
          ? presets
          : { [FIRST_START]: i18n('Chosen at the first start') },
    }
  }),
  appSwitch: Value.select({
    name: i18n('Apps may switch the model'),
    description: i18n(
      'The server runs one model at a time, for everyone. An app whose token has the switch scope (pairing can ask for it) may switch the model when this is on, and only when no answer is running and no other app has used the server in the last 5 minutes: it never stops anyone’s answer, and the next start runs the Model at start again. Off, only the console, the command line and schedules switch it.',
    ),
    footnote: i18n(
      'Off unless you want an app such as Fieldbook to switch the model itself. It applies at once; nothing restarts.',
    ),
    default: 'no',
    values: {
      no: i18n('No: only the console switches it (recommended)'),
      idle: i18n('When nobody else is using it: apps allowed to switch may'),
    },
  }),
})

export const config = sdk.Action.withInput(
  'config',

  async ({ effects }) => ({
    name: i18n('Configure'),
    description: i18n(
      'The console password, whether answers are computed in full, how long a conversation can be, which models to keep, the model at start, and whether apps may switch it',
    ),
    warning: null,
    allowedStatuses: 'any',
    group: null,
    visibility: 'enabled',
  }),

  inputSpec,

  // pre-filled with the current settings: the password from StartOS's store (it was made at install), the rest from
  // presets.json, where the console may have changed them too
  async ({ effects }) => {
    const s = await readSettings(effects)
    return {
      consolePassword:
        (await storeJson.read((x) => x.consolePassword).once()) ?? undefined,
      exactAnswers: s.exact_answers,
      context: s.context,
      denseSlots: s.dense_slots,
      packs: s.packs,
      bootPreset: s.boot_preset || FIRST_START,
      appSwitch: s.app_switch,
    }
  },

  async ({ effects, input }) => {
    const current = await storeJson.read((s) => s.consolePassword).once()
    if (input.consolePassword !== current) {
      // applied first: a password the console refuses is not stored, and the old one keeps working
      await applyConsolePassword(effects, input.consolePassword)
    }
    await storeJson.merge(effects, { consolePassword: input.consolePassword })
    const want: Settings = {
      exact_answers: input.exactAnswers,
      context: input.context,
      dense_slots: input.denseSlots,
      packs: input.packs,
      app_switch: input.appSwitch,
      boot_preset: input.bootPreset === FIRST_START ? '' : input.bootPreset,
    }
    const changed = await applySettings(effects, want)
    // the engine reads them when a preset starts: a running Outcrop restarts to use them now (not for who may switch,
    // which the gateway reads at once, nor for the boot preset, which the next start takes)
    if (changed.some((k) => RESTARTS.includes(k as keyof Settings))) {
      const st = await effects.getStatus({})
      if (st?.desired.main === 'running') await sdk.restart(effects)
    }
  },
)
