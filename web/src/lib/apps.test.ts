import { describe, expect, it } from 'vitest'
import { APPS, appById, DSH_DEEPSEEK_ROWS, DSH_OTHER_ROWS, fieldbookServer, matchesApp, smallestContext, type ConnectTarget } from './apps'

const target = (o: Partial<ConnectTarget> = {}): ConnectTarget => ({
  host: '192.0.2.20',
  openaiPort: 8080,
  ollamaPort: 11434,
  model: 'qwen3.8-flash-next',
  token: 'lls_Ab12Cd34_0123456789abcdefghijABCDEFGHIJ',
  context: 131072,
  images: false,
  ...o,
})

describe('the apps', () => {
  it('each has an id of its own', () => {
    expect(new Set(APPS.map((a) => a.id)).size).toBe(APPS.length)
  })
})

describe('DeepSeek Harness', () => {
  const dsh = appById('dsh')!
  const code = (id: string, t = target()) => dsh.snippets(t).find((s) => s.id === id)!.code

  it('lights up on the name the gateway gives its requests', () => {
    expect(matchesApp(dsh, 'DeepSeek Harness')).toBe(true)
    expect(matchesApp(dsh, 'SDK (js 7.59.0)')).toBe(false)
  })

  it("keeps the token in dsh's credentials file, never in its settings", () => {
    const t = target()
    // the line and its section only: dsh's file has version: 1 (and records:) already, and it refuses a key written twice
    expect(code('credentials')).toBe(`refs:\n  OUTCROP_API_KEY: ${t.token}`)
    expect(code('settings')).not.toContain(t.token)
    expect(code('settings')).toContain('apiKeyEnv: OUTCROP_API_KEY ')
  })

  it("makes this server dsh's only provider and its default model", () => {
    const s = code('settings')
    expect(s.startsWith('# The model: this server')).toBe(true)
    expect(s).toContain('\n- id: llm-pi-ai\n  config:\n    providers:\n      outcrop:\n')
    expect(s).toContain('baseURL: http://192.0.2.20:8080/v1\n')
    for (const line of ['api: openai-completions', 'cacheRetention: long', 'supportsDeveloperRole: false', 'maxTokensField: max_tokens',
      'supportsUsageInStreaming: true', 'thinkingFormat: qwen-chat-template', 'requiresReasoningContentOnAssistantMessages: true']) {
      expect(s).toContain(line)
    }
    expect(s).toContain('\n          - id: qwen3.8-flash-next\n')
    expect(s).toMatch(/\n {12}contextWindow: 131072 /)
    expect(s).toMatch(/\n {12}maxTokens: 16384\n/)
    expect(s).toContain('\n- id: agent-default-model\n  config: {provider: outcrop, model: qwen3.8-flash-next}\n')
    expect(code('settings', target({ host: 'YOUR-SERVER.local', openaiPort: 18080 }))).toContain('baseURL: http://YOUR-SERVER.local:18080/v1\n')
  })

  it("switches off each of dsh's rows that reach DeepSeek", () => {
    expect(DSH_DEEPSEEK_ROWS).toEqual([
      'llm-deepseek',
      'llm-deepseek-account',
      'deepseek-account',
      'session-telemetry-otel',
      'session-log-deepseek',
      'plugin-package-inventory-deepseek',
      'web-search-deepseek',
      'web-deepseek-api',
    ])
    const s = code('settings')
    for (const id of DSH_DEEPSEEK_ROWS) expect(s).toContain(`\n- {id: ${id}, disabled: true}`)
  })

  it('switches off the rows Fieldbook also does that reach the network or change dsh, and keeps a preset', () => {
    const s = code('settings')
    for (const row of DSH_OTHER_ROWS) expect(s).toContain(`\n${row}`)
    for (const id of ['web-fetch-http', 'session-title-llm', 'preset-ptc', 'preset-cordis', 'preset-minimal']) {
      expect(DSH_OTHER_ROWS).toContain(`- {id: ${id}, disabled: true}`)
    }
    expect(DSH_OTHER_ROWS).toContain('- {id: mcp-manager, config: {servers: {}}}')
    expect(DSH_OTHER_ROWS).toContain('- {id: ui-plugin-manager, config: {registryProbeEnabled: false}}')
    expect(s).not.toContain('preset-standard')
  })

  it('keeps plugin-manager on: the "standard" preset, the one sessions get, cannot start without it', () => {
    const s = code('settings')
    expect(s).not.toContain('{id: plugin-manager')
    expect(s).toContain("plugin-manager stays on: dsh's \"standard\" preset")
  })

  it('sends pictures only to a model that reads them', () => {
    expect(code('settings')).not.toContain('defaultInput')
    expect(code('settings', target({ images: true }))).toContain('\n        defaultInput: [text, image] ')
  })

  it('has the credentials file made readable only by you before the token goes in', () => {
    const s = dsh.snippets(target())
    expect(s.map((x) => x.id)).toEqual(['file', 'credentials', 'settings'])
    expect(s[0].code).toBe(
      "mkdir -p -m 700 ~/.dsh\ntest -s ~/.dsh/.credentials.yaml || (umask 077 && echo 'version: 1' > ~/.dsh/.credentials.yaml)\nchmod 600 ~/.dsh/.credentials.yaml",
    )
  })

  it('says what Fieldbook adds: the check at every start, and the sandbox', () => {
    expect(dsh.note).toMatch(/^Fieldbook .* by itself, and adds what this recipe cannot: it checks dsh's configuration every time it starts dsh/)
    expect(dsh.note).toContain('hides the token and your desktop session')
  })
})

describe('Fieldbook', () => {
  const fb = appById('fieldbook')!

  it('lights up on the name its X-Outcrop-App header gives its requests, not on DeepSeek Harness', () => {
    expect(matchesApp(fb, 'Fieldbook')).toBe(true)
    expect(matchesApp(fb, 'DeepSeek Harness')).toBe(false)
  })

  it("gives setup the server's name, with the API's port when it is not 8080", () => {
    expect(fb.snippets(target())[0].code).toBe('fieldbook setup --server 192.0.2.20')
    expect(fb.snippets(target({ host: 'YOUR-SERVER.local', openaiPort: 18080 }))[0].code).toBe(
      'fieldbook setup --server YOUR-SERVER.local:18080',
    )
  })

  it('says what it is, and links to its page', () => {
    expect(fb.about).toMatch(/^Fieldbook is /)
    expect(fb.link?.href).toBe('https://github.com/paulscode/fieldbook')
    expect(fb.steps).toHaveLength(2)
  })

  it('pairs: Connect leads with pairing for Fieldbook alone', () => {
    expect(fb.pairs).toBe(true)
    expect(APPS.filter((a) => a.pairs).map((a) => a.id)).toEqual(['fieldbook'])
  })

  it("its token by hand: the steps point at the panel's Paste a token instead, or setup's question", () => {
    expect(fb.steps?.[0]).toMatch(/Fieldbook panel: .*click Connect\. With pairing closed it says Pairing is not open, and offers Paste a token instead/)
    expect(fb.steps?.[1]).toMatch(/answer no when it asks to pair, and paste this token; then install the Fieldbook extension/)
  })

  it('the server as the panel and setup take it, without a token', () => {
    expect(fieldbookServer({ host: 'your-server.local', openaiPort: 8080 })).toBe('your-server.local')
    expect(fieldbookServer({ host: '192.0.2.20', openaiPort: 18080 })).toBe('192.0.2.20:18080')
    expect(fieldbookServer({ host: '2001:db8::20', openaiPort: 8080 })).toBe('[2001:db8::20]')
    expect(fieldbookServer({ host: '2001:db8::20', openaiPort: 18080 })).toBe('[2001:db8::20]:18080')
  })
})

describe('smallestContext', () => {
  it("is the smallest context of the server's presets, or 262,144 while they are not known", () => {
    expect(smallestContext([262144, 131072, 1048576])).toBe(131072)
    expect(smallestContext(undefined)).toBe(262144)
    expect(smallestContext([])).toBe(262144)
    expect(smallestContext([0, Number.NaN])).toBe(262144)
  })
})
