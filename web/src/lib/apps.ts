// The apps the Connect wizard knows: what each speaks, and the exact settings with a token filled in.

export type Dialect = 'openai' | 'anthropic' | 'ollama'

export interface ConnectTarget {
  /** e.g. 192.168.1.20 or myserver.local */
  host: string
  openaiPort: number
  ollamaPort: number
  model: string
  token: string
  /** the smallest context of the server's presets, in tokens: what one conversation can hold whichever preset runs */
  context: number
  /** the running model reads pictures (the gateway's /health) */
  images: boolean
}

export interface Snippet {
  id: string
  label: string
  lang: 'sh' | 'json' | 'yaml' | 'python' | 'js' | 'text' | 'powershell'
  /** where it goes, in plain words */
  where?: string
  code: string
}

export interface AppField {
  label: string
  value: string
  secret?: boolean
}

export interface ConnectApp {
  id: string
  name: string
  /** the app name the gateway gives its requests (common/apps.py) */
  recognizedAs: string[]
  dialect: Dialect
  blurb: string
  tokenName: string
  listeners: Array<'openai' | 'ollama'>
  fields: (t: ConnectTarget) => AppField[]
  snippets: (t: ConnectTarget) => Snippet[]
  steps?: string[]
  note?: string
  /** what the app is, in one sentence, for an app most people will not know yet */
  about?: string
  /** where to get the app */
  link?: { label: string; href: string }
  /** what the QR code holds */
  qr: (t: ConnectTarget) => string
  /** the app pairs with the server (it asks for its token, and the console approves it): Connect leads with pairing, and
   * making a token by hand is the second way */
  pairs?: boolean
}

const openaiBase = (t: ConnectTarget) => `http://${t.host}:${t.openaiPort}/v1`
const anthropicBase = (t: ConnectTarget) => `http://${t.host}:${t.openaiPort}`
const ollamaBase = (t: ConnectTarget) => `http://${t.host}:${t.ollamaPort}`

const openaiFields = (t: ConnectTarget): AppField[] => [
  { label: 'Base URL', value: openaiBase(t) },
  { label: 'API key', value: t.token, secret: true },
  { label: 'Model', value: t.model },
]

/** The server as `fieldbook setup --server` (and Fieldbook's panel) takes it: the name alone when the API is on 8080, else
 * name:port; an IPv6 address in brackets, as in a URL. */
export const fieldbookServer = (t: Pick<ConnectTarget, 'host' | 'openaiPort'>) => {
  const host = t.host.includes(':') && !t.host.startsWith('[') ? `[${t.host}]` : t.host
  return t.openaiPort === 8080 ? host : `${host}:${t.openaiPort}`
}

/** dsh 0.2.2's rows that reach DeepSeek's services: its API and account, telemetry, session logs, web search.  Fieldbook
 * switches the same ones off (its shared/src/rows.ts), and plugin-manager too, which this recipe keeps: dsh's
 * "standard" preset, the one a session gets here, needs it (Fieldbook brings presets of its own). */
export const DSH_DEEPSEEK_ROWS = [
  'llm-deepseek',
  'llm-deepseek-account',
  'deepseek-account',
  'session-telemetry-otel',
  'session-log-deepseek',
  'plugin-package-inventory-deepseek',
  'web-search-deepseek',
  'web-deepseek-api',
]

/** dsh 0.2.2's other rows that reach the network or let something change dsh, as Fieldbook sets them: its own web_fetch
 * (a GET to any address), MCP servers, the plugin installer's registry probe, a second request for every session's
 * title, and the presets that run programs the model writes or change dsh itself. */
export const DSH_OTHER_ROWS = [
  '- {id: web-fetch-http, disabled: true}',
  '- {id: mcp-manager, config: {servers: {}}}',
  '- {id: ui-plugin-manager, config: {registryProbeEnabled: false}}',
  '- {id: session-title-llm, disabled: true}',
  '- {id: preset-ptc, disabled: true}',
  '- {id: preset-cordis, disabled: true}',
  '- {id: preset-minimal, disabled: true}',
]

/** dsh 0.2.2's settings for this server: the only model provider (the token stays in dsh's credentials file, under
 * the name OUTCROP_API_KEY), the default model, and DeepSeek's services off. */
const dshPatch = (t: ConnectTarget) => `# The model: this server, as dsh's only provider
- id: llm-pi-ai
  config:
    providers:
      outcrop:
        displayName: Outcrop
        apiKeyEnv: OUTCROP_API_KEY            # the token's name in ~/.dsh/.credentials.yaml
        api: openai-completions
        baseURL: ${openaiBase(t)}${t.images ? '\n        defaultInput: [text, image]           # the model reads pictures' : ''}
        cacheRetention: long                  # sends the session's ID, so the server tells conversations apart
        timeoutMs: 7200000                    # wait up to 2 hours for an answer to begin (a long prompt, a busy server)
        streamIdleTimeoutMs: 7200000
        compat:
          supportsDeveloperRole: false
          maxTokensField: max_tokens
          supportsUsageInStreaming: true
          thinkingFormat: qwen-chat-template
          requiresReasoningContentOnAssistantMessages: true
        models:
          - id: ${t.model}
            name: Outcrop
            contextWindow: ${t.context}             # the smallest context of this server's presets
            maxTokens: 16384
            reasoningEfforts: {off: null, high: high}
- id: agent-default-model
  config: {provider: outcrop, model: ${t.model}}

# Nothing goes to DeepSeek
${DSH_DEEPSEEK_ROWS.map((id) => `- {id: ${id}, disabled: true}`).join('\n')}

# Nothing else reaches the network or changes dsh from outside
${DSH_OTHER_ROWS.join('\n')}
# plugin-manager stays on: dsh's "standard" preset, which every session here gets, cannot start without it.  It reaches
# npm or GitHub only when the agent installs or lists plugins, and asks you first.  The web_fetch and web_search tools
# stay listed and fail when called; the agent's own shell commands can still reach the network`

export const APPS: ConnectApp[] = [
  {
    id: 'claude-code',
    name: 'Claude Code',
    recognizedAs: ['Claude Code'],
    dialect: 'anthropic',
    blurb: 'Anthropic API on port 8080',
    tokenName: 'claude-code',
    listeners: ['openai'],
    fields: (t) => [
      { label: 'ANTHROPIC_BASE_URL', value: anthropicBase(t) },
      { label: 'ANTHROPIC_AUTH_TOKEN', value: t.token, secret: true },
      { label: 'ANTHROPIC_MODEL', value: t.model },
    ],
    snippets: (t) => [
      {
        id: 'env',
        label: 'Shell',
        lang: 'sh',
        where: 'In the terminal you start Claude Code from (or your shell profile)',
        code: `export ANTHROPIC_BASE_URL=${anthropicBase(t)}
export ANTHROPIC_AUTH_TOKEN=${t.token}
export ANTHROPIC_MODEL=${t.model}
export ANTHROPIC_SMALL_FAST_MODEL=${t.model}
claude`,
      },
      {
        id: 'settings',
        label: 'settings.json',
        lang: 'json',
        where: '~/.claude/settings.json',
        code: JSON.stringify(
          {
            env: {
              ANTHROPIC_BASE_URL: anthropicBase(t),
              ANTHROPIC_AUTH_TOKEN: t.token,
              ANTHROPIC_MODEL: t.model,
              ANTHROPIC_SMALL_FAST_MODEL: t.model,
            },
          },
          null,
          2,
        ),
      },
      {
        id: 'ps',
        label: 'PowerShell',
        lang: 'powershell',
        where: 'Windows',
        code: `$env:ANTHROPIC_BASE_URL = "${anthropicBase(t)}"
$env:ANTHROPIC_AUTH_TOKEN = "${t.token}"
$env:ANTHROPIC_MODEL = "${t.model}"
$env:ANTHROPIC_SMALL_FAST_MODEL = "${t.model}"
claude`,
      },
    ],
    qr: (t) => `ANTHROPIC_BASE_URL=${anthropicBase(t)}\nANTHROPIC_AUTH_TOKEN=${t.token}\nANTHROPIC_MODEL=${t.model}`,
  },
  {
    id: 'fieldbook',
    name: 'Fieldbook',
    recognizedAs: ['Fieldbook'],
    dialect: 'openai',
    blurb: 'Coding agent in VS Code',
    tokenName: 'fieldbook',
    listeners: ['openai'],
    about: 'Fieldbook is a coding agent in a VS Code panel: it runs DeepSeek Harness on your computer, with this server as its only model.',
    link: { label: 'Fieldbook on GitHub', href: 'https://github.com/paulscode/fieldbook' },
    fields: (t) => [
      { label: 'Server', value: fieldbookServer(t) },
      { label: 'Token', value: t.token, secret: true },
    ],
    steps: [
      "In VS Code's Fieldbook panel: type the server's name and click Connect. With pairing closed it says Pairing is not open, and offers Paste a token instead: choose it, and paste this token",
      'Or in a terminal on that computer: run the setup command below, answer no when it asks to pair, and paste this token; then install the Fieldbook extension in VS Code, whose panel finds what setup installed',
    ],
    snippets: (t) => [
      {
        id: 'setup',
        label: 'Setup',
        lang: 'sh',
        where: 'In a terminal on that computer',
        code: `fieldbook setup --server ${fieldbookServer(t)}`,
      },
    ],
    qr: (t) => `${fieldbookServer(t)}\n${t.token}`,
    pairs: true,
  },
  {
    id: 'dsh',
    name: 'DeepSeek Harness',
    recognizedAs: ['DeepSeek Harness'],
    dialect: 'openai',
    blurb: 'Coding agent (dsh 0.2.2)',
    tokenName: 'deepseek-harness',
    listeners: ['openai'],
    fields: openaiFields,
    steps: [
      "Make dsh's credentials file readable only by you before the token goes in it (File, below)",
      'Put the token in it (Token)',
      "Add the rows under Settings to dsh's settings for dsh web: this server as its only model, DeepSeek's services off",
      'Start dsh web again',
    ],
    snippets: (t) => [
      {
        id: 'file',
        label: 'File',
        lang: 'sh',
        where: "Once, in a terminal: it makes the file readable only by you and, unless it has something in it already, starts it as dsh does, with version: 1",
        code: `mkdir -p -m 700 ~/.dsh
test -s ~/.dsh/.credentials.yaml || (umask 077 && echo 'version: 1' > ~/.dsh/.credentials.yaml)
chmod 600 ~/.dsh/.credentials.yaml`,
      },
      {
        id: 'credentials',
        label: 'Token',
        lang: 'yaml',
        where:
          "~/.dsh/.credentials.yaml: add the line under refs:, and refs: itself if it is missing. Keep what is there already, and do not repeat version: or refs: (dsh refuses a file with a key twice)",
        code: `refs:
  OUTCROP_API_KEY: ${t.token}`,
      },
      {
        id: 'settings',
        label: 'Settings',
        lang: 'yaml',
        where: '~/.dsh/profiles/web/cordis.patch.yml, in place of the [] it starts with, or after the rows it already has',
        code: dshPatch(t),
      },
    ],
    note: "Fieldbook (in this list) sets all of this up by itself, and adds what this recipe cannot: it checks dsh's configuration every time it starts dsh, and runs the agent's commands in a sandbox that hides the token and your desktop session from them.",
    qr: (t) => `${openaiBase(t)}\n${t.token}`,
  },
  {
    id: 'open-webui',
    name: 'Open WebUI',
    recognizedAs: ['Open WebUI'],
    dialect: 'openai',
    blurb: 'OpenAI API connection',
    tokenName: 'open-webui',
    listeners: ['openai'],
    fields: openaiFields,
    steps: ['Admin Panel → Settings → Connections', 'Add an OpenAI API connection with the URL and key below', 'Save; the model appears in the model list'],
    snippets: (t) => [
      {
        id: 'docker',
        label: 'Docker env',
        lang: 'sh',
        where: 'Environment of the Open WebUI container',
        code: `OPENAI_API_BASE_URL=${openaiBase(t)}
OPENAI_API_KEY=${t.token}`,
      },
    ],
    qr: (t) => `${openaiBase(t)}\n${t.token}`,
  },
  {
    id: 'continue',
    name: 'Continue',
    recognizedAs: ['Continue'],
    dialect: 'openai',
    blurb: 'VS Code / JetBrains',
    tokenName: 'continue',
    listeners: ['openai'],
    fields: openaiFields,
    snippets: (t) => [
      {
        id: 'yaml',
        label: 'config.yaml',
        lang: 'yaml',
        where: '~/.continue/config.yaml',
        code: `models:
  - name: Qwen3.8 Flash (${t.host})
    provider: openai
    model: ${t.model}
    apiBase: ${openaiBase(t)}
    apiKey: ${t.token}
    roles: [chat, edit, apply]`,
      },
    ],
    qr: (t) => `${openaiBase(t)}\n${t.token}`,
  },
  {
    id: 'cline',
    name: 'Cline',
    recognizedAs: ['Cline'],
    dialect: 'openai',
    blurb: 'OpenAI Compatible provider',
    tokenName: 'cline',
    listeners: ['openai'],
    fields: openaiFields,
    steps: ['Cline settings → API Provider: “OpenAI Compatible”', 'Base URL, API Key and Model ID from below', 'Turn off “Supports Images” if you do not need pictures'],
    snippets: () => [],
    qr: (t) => `${openaiBase(t)}\n${t.token}`,
  },
  {
    id: 'aider',
    name: 'Aider',
    recognizedAs: ['Aider', 'aider'],
    dialect: 'openai',
    blurb: 'Terminal pair programmer',
    tokenName: 'aider',
    listeners: ['openai'],
    fields: openaiFields,
    snippets: (t) => [
      {
        id: 'env',
        label: 'Shell',
        lang: 'sh',
        code: `export OPENAI_API_BASE=${openaiBase(t)}
export OPENAI_API_KEY=${t.token}
aider --model openai/${t.model}`,
      },
    ],
    qr: (t) => `${openaiBase(t)}\n${t.token}`,
  },
  {
    id: 'zed',
    name: 'Zed',
    recognizedAs: ['Zed'],
    dialect: 'openai',
    blurb: 'OpenAI-compatible provider',
    tokenName: 'zed',
    listeners: ['openai'],
    fields: openaiFields,
    steps: ['Add the provider to settings.json', 'Agent panel → Settings → paste the token as its API key'],
    snippets: (t) => [
      {
        id: 'json',
        label: 'settings.json',
        lang: 'json',
        where: '~/.config/zed/settings.json',
        code: JSON.stringify(
          {
            language_models: {
              openai_compatible: {
                [t.host.split('.')[0] || 'computer']: {
                  api_url: openaiBase(t),
                  available_models: [{ name: t.model, display_name: 'Qwen3.8 Flash', max_tokens: 262144 }],
                },
              },
            },
          },
          null,
          2,
        ),
      },
    ],
    qr: (t) => `${openaiBase(t)}\n${t.token}`,
  },
  {
    id: 'librechat',
    name: 'LibreChat',
    recognizedAs: ['LibreChat'],
    dialect: 'openai',
    blurb: 'Custom endpoint',
    tokenName: 'librechat',
    listeners: ['openai'],
    fields: openaiFields,
    snippets: (t) => [
      {
        id: 'yaml',
        label: 'librechat.yaml',
        lang: 'yaml',
        code: `endpoints:
  custom:
    - name: "${t.host.split('.')[0] || 'computer'}"
      apiKey: "${t.token}"
      baseURL: "${openaiBase(t)}"
      models:
        default: ["${t.model}"]
        fetch: true
      titleConvo: true
      titleModel: "current_model"`,
      },
    ],
    qr: (t) => `${openaiBase(t)}\n${t.token}`,
  },
  {
    id: 'n8n',
    name: 'n8n',
    recognizedAs: ['n8n'],
    dialect: 'openai',
    blurb: 'OpenAI credentials',
    tokenName: 'n8n',
    listeners: ['openai'],
    fields: openaiFields,
    steps: ['Credentials → New → OpenAI', 'API Key: the token; Base URL: below', 'Use it in an OpenAI Chat Model node; type the model name by hand'],
    snippets: () => [],
    qr: (t) => `${openaiBase(t)}\n${t.token}`,
  },
  {
    id: 'home-assistant',
    name: 'Home Assistant',
    recognizedAs: ['Home Assistant'],
    dialect: 'ollama',
    blurb: 'Ollama integration, port 11434',
    tokenName: 'home-assistant',
    listeners: ['ollama'],
    fields: (t) => [
      { label: 'URL', value: ollamaBase(t) },
      { label: 'Token (Authorization: Bearer)', value: t.token, secret: true },
      { label: 'Model', value: t.model },
    ],
    steps: ['Settings → Devices & services → Add integration → Ollama', 'URL from below; pick the model', 'The gateway needs the token in an Authorization header'],
    note: 'If your Home Assistant cannot send the token header, Access has a token-less option for its address only, on the Ollama port only. It is off unless you turn it on.',
    snippets: (t) => [
      {
        id: 'curl',
        label: 'Check',
        lang: 'sh',
        code: `curl ${ollamaBase(t)}/api/tags -H "Authorization: Bearer ${t.token}"`,
      },
    ],
    qr: (t) => `${ollamaBase(t)}\n${t.token}`,
  },
  {
    id: 'openai-python',
    name: 'OpenAI SDK',
    recognizedAs: ['openai-python', 'openai-node'],
    dialect: 'openai',
    blurb: 'Python and JavaScript',
    tokenName: 'openai-sdk',
    listeners: ['openai'],
    fields: openaiFields,
    snippets: (t) => [
      {
        id: 'py',
        label: 'Python',
        lang: 'python',
        code: `from openai import OpenAI

client = OpenAI(base_url="${openaiBase(t)}", api_key="${t.token}")
r = client.chat.completions.create(
    model="${t.model}",
    messages=[{"role": "user", "content": "Hello from Python"}],
)
print(r.choices[0].message.content)`,
      },
      {
        id: 'js',
        label: 'JavaScript',
        lang: 'js',
        code: `import OpenAI from 'openai'

const client = new OpenAI({ baseURL: '${openaiBase(t)}', apiKey: '${t.token}' })
const r = await client.chat.completions.create({
  model: '${t.model}',
  messages: [{ role: 'user', content: 'Hello from JavaScript' }],
})
console.log(r.choices[0].message.content)`,
      },
    ],
    qr: (t) => `${openaiBase(t)}\n${t.token}`,
  },
  {
    id: 'anthropic-python',
    name: 'Anthropic SDK',
    recognizedAs: ['anthropic-python', 'anthropic-node'],
    dialect: 'anthropic',
    blurb: 'Python and JavaScript',
    tokenName: 'anthropic-sdk',
    listeners: ['openai'],
    fields: (t) => [
      { label: 'Base URL', value: anthropicBase(t) },
      { label: 'API key', value: t.token, secret: true },
      { label: 'Model', value: t.model },
    ],
    snippets: (t) => [
      {
        id: 'py',
        label: 'Python',
        lang: 'python',
        code: `import anthropic

client = anthropic.Anthropic(base_url="${anthropicBase(t)}", api_key="${t.token}")
m = client.messages.create(
    model="${t.model}",
    max_tokens=512,
    messages=[{"role": "user", "content": "Hello from Python"}],
)
print(m.content[0].text)`,
      },
      {
        id: 'js',
        label: 'JavaScript',
        lang: 'js',
        code: `import Anthropic from '@anthropic-ai/sdk'

const client = new Anthropic({ baseURL: '${anthropicBase(t)}', apiKey: '${t.token}' })
const m = await client.messages.create({
  model: '${t.model}',
  max_tokens: 512,
  messages: [{ role: 'user', content: 'Hello from JavaScript' }],
})
console.log(m.content[0].text)`,
      },
    ],
    qr: (t) => `${anthropicBase(t)}\n${t.token}`,
  },
  {
    id: 'ollama-python',
    name: 'Ollama clients',
    recognizedAs: ['ollama-python', 'ollama-js', 'Enchanted', 'Obsidian', 'Raycast'],
    dialect: 'ollama',
    blurb: 'ollama-python, Obsidian, Enchanted…',
    tokenName: 'ollama-client',
    listeners: ['ollama'],
    fields: (t) => [
      { label: 'Host', value: ollamaBase(t) },
      { label: 'Token (Authorization: Bearer)', value: t.token, secret: true },
      { label: 'Model', value: t.model },
    ],
    snippets: (t) => [
      {
        id: 'py',
        label: 'Python',
        lang: 'python',
        code: `from ollama import Client

client = Client(host="${ollamaBase(t)}", headers={"Authorization": "Bearer ${t.token}"})
r = client.chat(model="${t.model}", messages=[{"role": "user", "content": "Hello"}])
print(r.message.content)`,
      },
    ],
    qr: (t) => `${ollamaBase(t)}\n${t.token}`,
  },
  {
    id: 'curl',
    name: 'curl',
    recognizedAs: ['curl'],
    dialect: 'openai',
    blurb: 'A quick check from any computer',
    tokenName: 'curl-test',
    listeners: ['openai', 'ollama'],
    fields: openaiFields,
    snippets: (t) => [
      {
        id: 'chat',
        label: 'Chat',
        lang: 'sh',
        code: `curl ${openaiBase(t)}/chat/completions \\
  -H "Authorization: Bearer ${t.token}" \\
  -H "Content-Type: application/json" \\
  -d '{"model": "${t.model}", "messages": [{"role": "user", "content": "Say hello"}], "max_tokens": 64}'`,
      },
      {
        id: 'models',
        label: 'Models',
        lang: 'sh',
        code: `curl ${openaiBase(t)}/models -H "Authorization: Bearer ${t.token}"`,
      },
    ],
    qr: (t) => `${openaiBase(t)}\n${t.token}`,
  },
]

/** What one conversation can hold whichever preset runs: the smallest context of the server's presets, or 262,144 (the
 * Flash-Next presets' context) while they are not known. */
export function smallestContext(contexts: number[] | undefined): number {
  const known = (contexts ?? []).filter((c) => Number.isInteger(c) && c > 0)
  return known.length ? Math.min(...known) : 262144
}

export function appById(id: string | undefined | null): ConnectApp | undefined {
  return APPS.find((a) => a.id === id)
}

/** The gateway recognized this request as coming from the app (by User-Agent), or the request used its token. */
export function matchesApp(app: ConnectApp, recognized: string | null | undefined): boolean {
  return !!recognized && app.recognizedAs.some((n) => n.toLowerCase() === recognized.toLowerCase())
}

/** Monogram for an app name: "Claude Code" -> "CC", "n8n" -> "n8" */
export function monogram(name: string | null | undefined): string {
  if (!name) return '?'
  const words = name.replace(/[^A-Za-z0-9 ]/g, ' ').trim().split(/\s+/)
  if (words.length >= 2) return (words[0][0] + words[1][0]).toUpperCase()
  return name.slice(0, 2)
}
