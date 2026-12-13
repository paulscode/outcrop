# The chat API

The console's chat endpoints, for the web UI. [CONSOLE.md](CONSOLE.md) describes the chat as you use it. The code is in
`console/outcrop/console/chatapi.py` (routes), `chatrun.py` (answers and tools), `chatdb.py` (storage and search) and
`webtools.py` (search and pages). The tests in `console/tests/test_chat.py` show every call in use.

All calls need the console session, or an admin API token as `Authorization: Bearer` (for automation; it needs no
`X-Outcrop` header, and it never counts as the password entered again). Changes need the usual `X-Outcrop: 1` header and JSON bodies, exactly as the rest of
the console does (`api.post` in `web/src/lib/api.ts`).

Some calls here are for apps, on the API's ports instead (with [which model answers](#which-model-answers-for-apps)):
[the server's status](#the-servers-status-for-apps),
[a token revoking itself](#a-token-revokes-itself-for-apps) and [an app switching the model](#an-app-switches-the-model-for-apps).

## Objects

```ts
interface Chat {
  id: string
  space_id: string | null
  title: string
  title_source: 'none' | 'first' | 'auto' | 'user' // first: the question's first line; auto: written by the model
  pinned: boolean
  web: boolean // this chat's 🌐 switch
  thinking: boolean
  head: string | null // the newest message of the branch on screen
  suggested_space: string | null // a space id the model thinks fits; null when none or dismissed
  created_at: number // unix seconds
  updated_at: number
  messages: number // count, all versions
  running: boolean // an answer is being written now
}

interface Space {
  id: string
  name: string // unique, case-insensitive; at most 40 characters
  emoji: string // '' or one emoji
  color: '' | 'slate' | 'red' | 'orange' | 'amber' | 'green' | 'teal' | 'sky' | 'blue' | 'violet' | 'pink'
  instructions: string // up to 8000 characters; every chat in the space gets them
  web: boolean | null // a default for new chats here (null: the global default)
  thinking: boolean | null
  sort: number
  chats: number // count
  created_at: number
  updated_at: number
}

interface Message {
  id: string
  chat_id: string
  parent_id: string | null
  role: 'user' | 'assistant' | 'note' // note: the summary a "continued" chat starts from
  content: string // Markdown (answers); the user's text
  reasoning: string // the model's thinking, if any
  images: string[] // data: URLs (user messages)
  tools: ToolCall[] // in the order they ran
  sources: Source[] // numbered 1..n across the answer; [n] in content refers to these
  stats: {
    preset?: string
    web?: boolean
    thinking?: boolean
    tool_calls?: number
    requests?: number
    ms?: number
    ttft_ms?: number | null
    prompt_tokens?: number
    context_tokens?: number
    completion_tokens?: number
    tok_s?: number
    finish?: string
  }
  status: 'done' | 'streaming' | 'stopped' | 'error'
  error: string | null
  created_at: number
  versions: { index: number; count: number; ids: string[] } // siblings: ‹ index+1 / count ›
}

interface ToolCall {
  id: string
  name: 'web_search' | 'open_page' | string
  args: { query?: string; url?: string }
  state: 'running' | 'waiting' | 'done' | 'error' | 'refused' | 'declined' | 'skipped' | 'stopped'
  // waiting: "ask before opening pages" is on; answer it with POST .../tools/{id}
  at: number // where in `content` the call happened (characters): draw the call there
  summary?: string // the line to show: 'Searched "x" · 5 results', 'Read nvidia.com · Title', 'Refused a link…'
  url?: string // the page waiting for your yes or no
  ms?: number
  chars?: number
  links?: string[]
}

interface Source {
  n: number
  url: string
  title: string
  domain: string
  snippet?: string
  kind: 'result' | 'page'
  opened?: boolean // the model read the page, not just the search result
}
```

Show as citations only the sources whose `[n]` appears in the answer. List the opened ones first.

## Chats

**Input rules:**
- Booleans must be JSON booleans (`true`/`false`), and numbers whole numbers; anything else is a 400.
- A message holds at most 200 KB of text and 8 pictures, each at most 8 MB, as PNG, JPEG, GIF or WebP `data:` URLs,
  and 32 MB in all. A 9th picture, a picture over 8 MB or another type is a 400; a body over 32 MB a 413.
- `/head` answers 409 while an answer is being written and 404 for a message not in the chat; `/summarize` 502 when the
  engine fails.
- Settings changes that widen access need the password entered in the last 10 minutes (403 `{detail: {reauth: true, message}}`; a token
  session can't make them): `web_allowed` or `apps_any_link` on, `web_default` on, `ask_before_open` off, and
  `max_tool_calls` or `tool_time_s` raised.
- An answer can also end in an error saying it was cut off, or that the model kept asking for tools.
- A summary note carries `stats.carried_links`: the links the old chat could open.

| Call | What |
| --- | --- |
| `GET /api/chats?space=ID\|none&limit=&before=` | `{chats: Chat[], running: {chat_id: message_id}}`, newest first. |
| `POST /api/chats {space_id?, web?, thinking?, content?, images?}` | A new chat. With `content` (or `images`), its first question is sent at once: `{chat, user, assistant}`; then open the stream. `web` defaults to the space's, then to `web_default`; `thinking` to the space's, then on. |
| `GET /api/chats/{id}` | `{chat, messages: Message[] (the branch on screen, root first), context: {used, max}, space, suggested_space}`. `context.max` is the running preset's context window. |
| `PATCH /api/chats/{id} {title?, space_id?, pinned?, web?, thinking?, suggested_space: null?}` | Rename (`title_source` becomes `user`; never replaced after). Move (`space_id: null` for no space). `suggested_space: null` dismisses the suggestion. |
| `DELETE /api/chats/{id}?stop=1` | Delete for good: `{chats: 1, messages: n, ids}`. While an answer is being written: 409, or with `stop=1` it is stopped first. |
| `POST /api/chats/delete {ids, stop?}` | Several (at most 500): `{chats, messages, ids}`. 409 if one is answering, unless `stop: true`. |
| `POST /api/chats/move {ids, space_id}` | Several. `{moved: n}`. |
| `POST /api/chats/{id}/turns {content, images?, parent_id?, web?, thinking?}` | Ask. `parent_id`: edit an earlier question by sending its parent, a finished answer or a note (`""` for the first question); this makes a new version. `{user, assistant, chat}`. 409 if an answer is already being written. `web` and `thinking` apply only if the turn starts. |
| `POST /api/chats/{id}/turns {regenerate: ANSWER_ID}` | Another answer to the same question (a new version). |
| `POST /api/chats/{id}/stop` | Stop the answer; what was written is kept (`status: 'stopped'`). |
| `GET /api/chats/{id}/stream` | Server-sent events for the answer being written (below). With nothing running it sends `{type: 'idle'}` and ends. |
| `POST /api/chats/{id}/head {message_id}` | Show another version: that message and the newest branch under it. Returns the same as `GET /api/chats/{id}`. |
| `POST /api/chats/{id}/tools/{call_id} {allow}` | The answer to a `waiting` page (ask before opening). |
| `POST /api/chats/{id}/title` | Ask the model for a title again; it replaces any title, yours too (only the automatic title never replaces yours). Returns the Chat. It waits for an idle engine, at most 30 s. |
| `POST /api/chats/{id}/summarize` | A new chat that starts from a summary of this one: `{chat}`. It takes as long as an answer (10–60 s). |
| `GET /api/chats/{id}/export` | Markdown (an attachment). |
| `GET /api/chats/export` | Every chat as JSON (an attachment). |
| `GET /api/chats/stats` | For Overview: `{chats, messages, spaces, answers, searches, pages, refused, since}`. The last four count from local midnight. |
| `GET /api/chats/search?q=&space=&limit=` | `{q, results: [{chat, score, msg_id \| null, snippet: {text, highlights: [[start, end]]} \| null}]}`. `msg_id` is the message that matched (null: the title matched). `q` may contain `in:NAME` to narrow to a space (prefix match on the name). It is forgiving of typos. |

### The answer stream

`GET /api/chats/{id}/stream` sends `data: {json}` lines:

| `type` | Fields | Meaning |
| --- | --- | --- |
| `snapshot` | `message_id, content, reasoning, tools, sources, rid, rid_at, status` | Everything so far. Always first: replace, don't append. |
| `request` | `rid, at` (when it was sent, server time) | Each request to the engine (one per tool round). The live `requests` topic has that request's phase: held during a switch, reading the prompt with %, writing. |
| `delta` | `content?`, `reasoning?` | Append. |
| `tool` | `tool: ToolCall` | Upsert by `tool.id`. |
| `sources` | `sources: Source[]` | Replace. |
| `done` / `stopped` | `stats` | The end. Reload the chat for the final message. |
| `error` | `error, status?` | The end. The message keeps `status: 'error'` and the error text. |
| `idle` | | Nothing is running. |

Comment lines (`: keepalive`) come every 15 s. If the connection breaks, open it again: you get a fresh snapshot.
`EventSource` works (it sends the cookie).

## Spaces

| Call | What |
| --- | --- |
| `GET /api/spaces` | `Space[]` in order. |
| `POST /api/spaces {name, emoji?, color?, instructions?, web?, thinking?}` | Create. 400 for a duplicate name. |
| `PATCH /api/spaces/{id} {...}` | Change. |
| `PUT /api/spaces/order {ids}` | Reorder. |
| `DELETE /api/spaces/{id}?chats=keep\|delete` | `keep` (the default) moves its chats to no space. `{space, chats, deleted_chats, ids}`. With `delete`, a `chat.deleted` event goes out for each chat. |

## Settings

`GET /api/chat/settings`:

```ts
{
  web_allowed: boolean // the master switch: false blocks web for every chat and greys out 🌐
  web_default: boolean // 🌐 for new chats
  apps_any_link: boolean // apps' web tools (POST /tools/mcp) may open any public link; off by default
  ask_before_open: boolean
  suggest_spaces: boolean
  max_tool_calls: number // 1..20
  tool_time_s: number // 10..300
  web_ready: boolean // search is reachable and allowed
  web_status: { ready: boolean; why: string | null; search: boolean | null; fetch: boolean | null; checked: number }
}
```

`PUT /api/chat/settings {any of those}` returns the same. Turning `web_allowed` on needs the password entered in the
last 10 minutes: a 403 with `{detail: {reauth: true, message}}`, the same as the other changes that widen access, already handled by the
UI's reauth dialog.

## Live updates

Subscribe to the WebSocket topic **`chats`**, the same way as the other topics. Events (`d`):

- `{type: 'chat', chat, running?, titled?}`: a chat was created or changed (title, space, pin, running). `titled: true`
  means the model just wrote the title, so animate it in.
- `{type: 'chat.deleted', id}`
- `{type: 'space', space}`, `{type: 'spaces', spaces}`
- `{type: 'space.deleted', id, chats: 'keep'|'delete'}`

These keep the sidebar the same on every open console.

## The server's status, for apps

`GET /v1/outcrop/status` on the API's ports (`http://YOUR-SERVER.local:8080`, `:8443` and the Ollama port `:11434`), with
the app's own token as `Authorization: Bearer` or `x-api-key`. It tells an app what the server is doing, so a coding
agent can show honest progress ("queued: 1 request ahead of you", "reading the prompt: about 3,300 of 12,200 tokens",
"answering: 850 tokens") and need not start more conversations than the server can serve. The gateway answers it itself
(`gateway/status.py`); `/health` lists `"status"` in its `features` on servers that have it.

**Rules:**
- Any valid token may ask, whatever its scopes. The token's ports and allowed addresses still apply (403). Without a
  usable token it is a 401, also while the API is open and with the token-less Ollama option, and so is a request
  that carries a key that is no token beside a valid one.
- It is never held during a switch: it waits only for the engine's figures (below). It does not count against the
  token's own limits: a token allowed one request at a time can ask about that request. It has a limit of its own, five
  a second per token (ten at once); beyond it the answer is a 429 with `Retry-After`.
- Asking is a use of the token (the console shows when it was last used, from where and by which app), noted at most
  once a minute for each address it asks from; no row goes in the request log.
- A token sees its own requests in detail, and everyone else's only as counts and in the medians of `speed` (below).
- The engine's figures in it come from the gateway's last reading of the engine while that is at most a second old;
  after that, from a new reading, which every app asking meanwhile waits for. So the gateway asks the engine at most
  once a second, however many apps ask. A reading the engine does not answer within two seconds is empty, and the
  engine's figures are then null: no app gets an older reading in its place, nor waits more than about two and a half
  seconds.

**How often:** once a second while one of your requests is in flight. Not at all while you have none: `/health`, which
needs no token, says whether the server is up.

```ts
interface Status {
  server: { version: string; features: string[] } // features: ['status', 'self-revoke', 'pairing', 'ca', 'switch'], as /health has them
  engine: {
    state: 'ready' | 'loading' | 'switching' | 'unavailable' // /health's status, with ready for 'ok'
    reason: string // why it is not ready, in words; '' when it is
    since: number // unix seconds: when this state began (to within a second), or when the gateway started, if later
    preset: string | null // the preset that runs (that ran last, while it is not ready)
    model: string // the server's own model ID (qwen3.8-flash-next), whatever runs: the name to send
    // running_model, context and images: the engine's own, as last known while it is not ready.  running_model: the ID
    // of the model that runs (qwen3.8-flash-next for the Flash-Next presets, qwen3.8-27b for the dense one, qwen4-35b-a3b
    // for qwen4, deepseek-v4.1-flash for deepseek)
    running_model: string | null
    context: number | null // the tokens one conversation can hold
    images: boolean | null // it reads pictures
    kind: 'strata' | 'llama.cpp' // llama.cpp for the dense and qwen4 presets
    switch: Switch | null // the switch in progress, as the console tells it; null when none
    // the last switch that ended (at: unix seconds); error: why it failed, in one line (null when ok).  A switch that
    // fails once the preset that ran was stopped starts that one again, and its error ends with "<preset> runs again"
    // (or "did not start again either")
    last_switch: { to: string; at: number; by: By; ok: boolean; error: string | null } | null
  }
  speed: {
    reads_tok_s: number | null // prompt tokens read a second: the median of recent requests that read 1,000 or more
    writes_tok_s: number | null // tokens written a second: the median of recent requests that wrote 50 or more
  }
  conversations: {
    at_once: number | null // requests the engine works on at the same moment; null: not known right now, assume 1
    // at most this many conversations can take turns without their prompts being read again; null: not known right
    // now (the engine's cache figures are missing), assume 1
    kept_ready: number | null
    // the engine's own figures: Strata's conversation cache, or a dense preset's llama.cpp prompt cache in RAM (its
    // budget only: slots and parked are null); and what one conversation kept ready takes of budget_mib (below)
    cache: {
      slots: number | null; parked: number | null; budget_mib: number | null
      // about base_mib + kib_per_token x tokens / 1024 MiB a conversation, a few turns in; null when the server has no
      // figure for the preset that runs, its cache is off, or the engine cannot be asked
      per_conversation: { base_mib: number; kib_per_token: number } | null
      // conversations kept ready that take none of the budget: 1 for Strata (the one in use), at_once for a dense
      // preset (one a slot); null when not known
      outside_budget: number | null
    }
    recent: { yours: number; others: number; window_s: 300 } // conversations answered lately (see Conversations)
  }
  // the engine's own count of the requests it works on and of those waiting their turn: everyone's, also those that did
  // not come through the gateway; never more running than at_once (a dense preset's others wait); null when it does
  // not report them
  queue: { running: number | null; waiting: number | null }
  presets: Preset[] // every preset of the server

  you: {
    // this token's public ID, name and limits (never the token itself); networks: the addresses it may be used from
    token: { id: string; name: string; scopes: string[]; expires_at: number | null; networks: string[];
             rpm: number | null; concurrency: number | null }
    // your generations in flight (chat, messages, responses, Ollama chat and generate), the oldest first; not a count
    // of tokens, the model list or a web tool call
    requests: Request[]
    // whether this token may switch the server's model now (POST /v1/outcrop/switch): true, or why not, by the same
    // rules as the switch's refusals (an app switches the model, below).  Its kind of refusal: scope (the token lacks
    // the switch scope), disabled (Apps may switch the model is off), switching, not_ready, busy, others_recent
    may_switch: true | 'scope' | 'disabled' | 'switching' | 'not_ready' | 'busy' | 'others_recent'
    // this token's last request to switch, of the last 10 minutes, and what became of it; null when none
    switch_request: SwitchRequest | null
  }
  web: { enabled: boolean } // this token may use the web tools (CONNECT-WEB.md) and Internet access is on
}

interface Preset {
  name: string
  model: string // the server's model ID and the preset's name (qwen3.8-flash-next:dense), as before model_id existed; it answers to it while it runs
  model_id: string // the ID of the model it runs: qwen3.8-flash-next, qwen3.8-27b (dense), qwen4-35b-a3b (qwen4) or deepseek-v4.1-flash (deepseek)
  label: string // the model's short name: 'Flash-Next', 'Dense', 'Qwen4' or 'DeepSeek'
  summary: string | null // the preset's description: what it trades, in one sentence
  context: number | null // the tokens one conversation can hold
  running: boolean // it runs now
  default: boolean // it is the one started at boot
  at_once: number // requests it works on at the same moment
  can_run: true | 'not downloaded' | 'only the model that runs is kept (a switch from the console downloads another)' // whether an app's switch to it could start
  // kept_ready's rule for this preset as configured (below), without what its cache did lately: what it would keep
  // ready if it ran; null when its configuration does not say
  kept_ready: number | null
  // speed's figures for this preset: of the last hour while it runs; else those it had when it last ran (null until
  // it has run since the gateway started)
  speed: { reads_tok_s: number | null; writes_tok_s: number | null }
}

interface Switch {
  to: string // the preset it switches to
  from: string | null // the one that ran
  started_at: number | null // unix seconds
  estimate_s: number | null // about how long it takes, from earlier switches to that preset
  // waiting: for running requests before it starts; plan, hold (new requests wait), drain (running ones finish), stop,
  // start, load (the model loads), ready; restore: it failed, and the preset that ran starts again
  phase: 'waiting' | 'plan' | 'hold' | 'drain' | 'stop' | 'start' | 'load' | 'ready' | 'restore'
  by: By
}

// who started a switch, never a name: you (this token), another app (another token), or the server (the console, a
// schedule, the command line, Telegram)
type By = 'you' | 'another app' | 'the server'

interface SwitchRequest {
  id: number
  to: string // the preset asked for
  at: number // when it was asked (unix seconds)
  // waiting: for the console to take it (a second at most); taken: the console checked the rules again and started the
  // switch, which asks a third time once new requests are held; started: it goes ahead (engine.switch, then
  // engine.last_switch, say the rest); refused: it was given up before anything stopped; failed: it went ahead and
  // did not finish (the preset that ran starts again; engine.last_switch says why); expired: the console did not take
  // it within 30 seconds (it is not running)
  state: 'waiting' | 'taken' | 'started' | 'refused' | 'failed' | 'expired'
  // refused: why, in may_switch's words (busy and others_recent also for someone who came in the second before the
  // hold), or low_ram (the preset would not fit in the RAM free now), gateway (the console could not ask it),
  // switching (another switch started meanwhile), cancelled (someone cancelled it in the console before anything
  // stopped); failed: failed; expired: console; null otherwise
  reason: string | null
}

interface Request {
  rid: string // the request's X-Request-Id
  conversation: string | null // the prompt_cache_key it came with
  phase: 'held' | 'waiting' | 'queued' | 'reading' | 'thinking' | 'answering'
  ahead: number | null // queued: how many requests wait before it in the engine's queue; 0 once it is worked on
  started_at: number // unix seconds
  held_ms: number // how long the gateway has held it during a switch or a start
  // the engine's figures for this request, filled only when the server can tell which of the engine's requests is yours
  reading_for_s: number | null // reading: for how long
  prompt_tokens: number | null // the prompt's size, in tokens
  // reading: what the engine has read; null until it finishes its first chunk (its prefill_cap: 8,192 tokens on the
  // measured server, it varies) and while it reads another prompt at the same time
  prompt_read: number | null
  written: number // tokens written so far, thinking included
}
```

- **Every field is always there**, `null` when it is not known.
- **Phases.** `held`: the gateway holds it while a preset starts or the server switches. `queued`: it waits its turn at
  the engine. `reading`: the engine reads its prompt. `thinking` and `answering`: it is being written (an answer that is
  not streamed may show `reading` until it comes, when the engine does not say it is writing). `waiting`: the engine has
  it, queued or reading, but the server cannot tell which of the engine's requests is yours, so it shows none of the
  engine's figures for it (`ahead`, `reading_for_s`, `prompt_tokens` and `prompt_read` are null); `queue` still says how
  busy the engine is.
- **Which of the engine's requests is yours.** The engine gives each request an id of its own, not the `X-Request-Id`
  the gateway sends, so the server pairs them by time, on the machine's one clock: when the gateway passed the request
  on (after any hold) and when the engine queued one. The engine queues a request once it has read it and counted its
  tokens, measured at 0.02 s for 2,500 prompt tokens up to 0.19 s for 250,000 (a 1 MB body), so the server allows a
  window of a second, plus a second for every 4 MiB of body. It pairs only when that is unambiguous: the window has
  closed, exactly one of the engine's requests was queued in it and no other request passed on could be that one, every
  request the engine queued since is one the gateway passed on, no request passed on before is still missing from the
  engine's list, and no answer to yours has started (from then on its own request may have left the list). Requests
  passed on close together, or a request that reached the engine another way (Strata's own page, through the console)
  close to yours, leave yours `waiting`. A pairing that becomes doubtful is dropped. So the engine's figures appear a
  second or so after the request starts, only while it waits or is read, and only when the server is sure they are yours.
- **What this cannot rule out.** If the engine lists your request later than its window, and meanwhile another request
  is queued in that window, the server takes that one for yours until your own appears. The window is several times
  what was measured, even for a full context, so this needs an engine far slower than measured. Pairing exactly would
  need the engine to keep the gateway's `X-Request-Id` as its request's id.
- **Conversations.** A request's `prompt_cache_key` (in OpenAI chat and Responses bodies) names its conversation when it
  is 1 to 120 printable characters; without one, each app of a token counts as one conversation. `recent` counts those
  the engine started an answer for in the last five minutes (a request refused, or still waiting, does not count), at
  most 32 for a token (or, without one, an address, an IPv6 address's /64 as one): a client that sends a new key with
  every request, or from every address it has, cannot crowd out everyone else's.
- **kept_ready is an upper bound, met with short conversations.** A long conversation takes more of the cache's budget
  (8.5 GB for 500K tokens), so fewer of them fit. The engine keeps its cache slots plus the conversation in use, but on
  a server with little RAM it keeps no parked conversations (measured with 32 GB), and it decides that from figures an
  app cannot see. So the base is a rule of thumb: the cache's slots + 1 with 40 GiB of RAM or more (a 32 GB server
  reports about 31 GiB, a "48 GB" one a little under 48), else just the one in use. What the cache did in the last ten
  minutes comes first: if it let a conversation go while it held fewer than its slots, it says the most it held parked
  in those ten minutes, plus the one in use; if it kept conversations parked on a small server, it counts them. Never
  more than the cache's slots + 1. Conversations beyond it have their whole prompt read again when their turn comes.
- **A dense preset (llama.cpp)** keeps the conversation of each of its slots (`at_once`), and the prompts that leave a
  slot in a prompt cache in RAM, restored in about a second. Its budget is `cache.budget_mib` (8,192 MiB as Outcrop
  starts it; `null` with `cache.slots` and `cache.parked`, which llama.cpp does not report, when it has no limit).
  `kept_ready` is `at_once` + 2 with 8,192 MiB or more, + 1 with 2,048 or more, else `at_once`. Measured with 8,192 MiB
  on two M6000s: a kept prompt takes about 1 GiB at 4K tokens and up to 5 GiB at 42K, so one slot kept about 7 short
  conversations, 3 of 11K tokens and 2 of 42K; four slots about 6 short ones.
- **Long conversations: `cache.per_conversation`.** What one conversation kept ready takes of `budget_mib`, a few turns
  in: about `base_mib` + `kib_per_token` × tokens ÷ 1024 MiB. So conversations of `tokens` tokens each that can take
  turns are about `outside_budget` + ⌊`budget_mib` ÷ that⌋ (at most `slots`, when it is not null), and never more than
  `kept_ready`, which also carries the rule for small servers and what the cache did lately. The figures come from a
  table in the server, by model pack (docs/FINDINGS.md, "What a kept conversation takes"): Flash-Next 450 MiB + 20 KiB
  a token (10K tokens: about 645 MiB; 42K: 1,270; 99K: 2,383), the dense model 600 MiB + 140 KiB a token (4K: about
  1,155 MiB; 42K: 6,377; beyond about 55K tokens one no longer fits llama.cpp's 8 GiB prompt cache, so only the
  conversation in use is kept). A long conversation grows by a few hundred MB a turn beyond them, so a long agent session
  may keep fewer than this says; `kept_ready` falls then, from what the cache did.
- **Presets and switches.** `presets[].kept_ready` and `presets[].speed` describe a preset before anyone switches to it.
  `engine.switch` says where a switch is while it runs; the gateway has it from the console, so it is null when the
  console does not say (a switch it has said nothing of for 15 minutes is taken as over). While an app's request waits
  for the console to take it (a second at most), it is there too, with phase `waiting`. `engine.last_switch` is the
  last switch that ended, also one that failed (`ok: false`), from the console's record.
- **speed** is the gateway's own measurement, from the engine's timings at the end of each answer of the preset that runs
  now: OpenAI chat and Responses answers for both; Ollama answers for writing only (they do not say how much of the
  prompt was reused); Anthropic answers carry no timings. Short requests are left out because a request that reuses a
  conversation reads a few dozen tokens, far more slowly per token. Each figure is the median of other tokens' such
  requests of the last hour, once there are five of them by at least three tokens (requests without a token count among
  the requests, never among the tokens); until then the median of your own, once you have five; else null. It has two
  significant figures, and each token's last 32 requests count. Your own requests never take part in a median of
  others': with a few slow and a few fast of its own, a token could otherwise read another's request from it. What a
  median can still tell: when a single request is the one that changes it, the change says roughly how fast that
  request was, never whose it was.

```json
{
  "server":  {"version": "0.1.0", "features": ["status", "self-revoke", "pairing", "ca", "switch"]},
  "engine":  {"state": "ready", "reason": "", "since": 1794019006.2, "preset": "speed",
              "model": "qwen3.8-flash-next", "running_model": "qwen3.8-flash-next", "context": 262144, "images": true,
              "kind": "strata", "switch": null,
              "last_switch": {"to": "speed", "at": 1794018960.4, "by": "the server", "ok": true}},
  "speed":   {"reads_tok_s": 200.0, "writes_tok_s": 44.0},
  "conversations": {"at_once": 1, "kept_ready": 3,
                    "cache": {"slots": 2, "parked": 1, "budget_mib": 8192,
                              "per_conversation": {"base_mib": 450, "kib_per_token": 20}, "outside_budget": 1},
                    "recent": {"yours": 1, "others": 0, "window_s": 300}},
  "queue":   {"running": 1, "waiting": 0},
  "presets": [{"name": "speed", "model": "qwen3.8-flash-next:speed", "model_id": "qwen3.8-flash-next", "label": "Flash-Next",
               "summary": "Q2_0 pack, 2.4 bits/weight: the fastest; task average 89.1 against the original's 93.1",
               "context": 262144, "running": true, "default": true, "at_once": 1, "can_run": true, "kept_ready": 3,
               "speed": {"reads_tok_s": 200.0, "writes_tok_s": 44.0}},
              {"name": "dense", "model": "qwen3.8-flash-next:dense", "model_id": "qwen3.8-27b", "label": "Dense",
               "summary": "Qwen3.8-27B, a dense model, at Q8_0 on both cards with drafts: …", "context": 262144,
               "running": false, "default": false, "at_once": 1, "can_run": true, "kept_ready": 3,
               "speed": {"reads_tok_s": 110.0, "writes_tok_s": 27.0}}],
  "you": {"token": {"id": "Ab12Cd34", "name": "laptop", "scopes": ["inference"], "expires_at": null,
                    "networks": ["192.168.1.0/24"], "rpm": null, "concurrency": null},
          "requests": [{"rid": "req_9f2c41d07a1b", "conversation": "session-5af7", "phase": "reading", "ahead": 0,
                        "started_at": 1794019001.4, "held_ms": 0, "reading_for_s": 16.5,
                        "prompt_tokens": 12200, "prompt_read": null, "written": 0}],
          "may_switch": "scope", "switch_request": null},
  "web": {"enabled": false}
}
```

```sh
curl -s http://YOUR-SERVER.local:8080/v1/outcrop/status -H "Authorization: Bearer $TOKEN"
```

## Which model answers, for apps

The server runs one model at a time, for everyone: a Flash-Next preset (`speed`, `balanced`, `quality` and their
million-token versions), on the M6000 servers the `qwen4` preset (Qwen4-35B-A3B), on the two-card servers the dense
preset, Qwen3.8-27B, or on the GB10 the `deepseek` preset (DeepSeek-V4.1-Flash). Each model has its own ID, and each preset an alias:

| Model | ID | Aliases |
| --- | --- | --- |
| Flash-Next | `qwen3.8-flash-next` | `qwen3.8-flash-next:speed`, `…:balanced`, `…:quality`, … |
| Qwen3.8-27B (dense) | `qwen3.8-27b` | `qwen3.8-27b:dense`, and `qwen3.8-flash-next:dense` (what it answered to before it had its ID) |
| Qwen4-35B-A3B | `qwen4-35b-a3b` | `qwen4-35b-a3b:qwen4`, and `qwen3.8-flash-next:qwen4` |
| DeepSeek-V4.1-Flash | `deepseek-v4.1-flash` | `deepseek-v4.1-flash:deepseek`, and `qwen3.8-flash-next:deepseek` |

What a request's `model` means (chat, messages and count_tokens, Responses, Ollama's chat and generate):

| The request names | It gets |
| --- | --- |
| The server's own name, `qwen3.8-flash-next` (presets.json `server.model_id`) | whatever runs, also while the dense model runs: "the server's model". Apps that do not choose a model should send this |
| A name the server does not know (`gpt-4`), or none | whatever runs |
| The model that runs, or any alias of a preset of it (`qwen3.8-flash-next:balanced` while `speed` runs) | whatever runs: within one model the preset is not checked |
| Another model of this server (`qwen3.8-27b` while a Flash-Next preset runs; `qwen3.8-flash-next:speed` while the dense one runs) | **409**, never a switch (below) |

Names are compared without spaces around them and whatever their case (Ollama's are not case sensitive), and an
Ollama name's `:latest` counts as the name without it; anything else the server does not recognise gets whatever runs.
The checks hold only while the server knows what runs: while the engine starts or has just switched, a request goes
on as before. `qwen3.8-flash-next` is both the server's name and Flash-Next's ID: an app that wants Flash-Next and
nothing else names one of its aliases. `/health`'s `model` and the status's `engine.model` are always the server's own
name; the running model's ID is beside them, as `running_model`.

**What is refused now that was answered before** (servers with more than one model: the M6000 servers, with Qwen4,
the two-card ones, with the dense model too, and the GB10, with DeepSeek; a server with one model refuses nothing):

| While | Refused names |
| --- | --- |
| A Flash-Next preset runs | `qwen3.8-27b`, `qwen3.8-27b:dense`, `qwen3.8-flash-next:dense`; `qwen4-35b-a3b`, `qwen4-35b-a3b:qwen4`, `qwen3.8-flash-next:qwen4` (with `:latest` or not) |
| The dense preset runs | every Flash-Next alias: `qwen3.8-flash-next:speed`, `…:balanced`, `…:quality`, `…:speed-1m` …; Qwen4's ID and aliases |
| The qwen4 preset runs | every Flash-Next alias; the dense model's ID and aliases |
| The deepseek preset runs (the GB10) | every Flash-Next alias |
| A Flash-Next preset runs on the GB10 | `deepseek-v4.1-flash`, `deepseek-v4.1-flash:deepseek`, `qwen3.8-flash-next:deepseek` |

So an app that saved `qwen3.8-27b` (or a Flash-Next alias) from the model list while the other model ran gets a 409
after a switch: give it `qwen3.8-flash-next`, which is never refused.

**The 409** is in the route's own format, and says what runs (to a request without a token, while the API is open or
with the token-less Ollama option, only that the model is not running, without `outcrop`). A switch changes the model for everyone, so a request never
starts one; the console does (the Presets page, `outcrop switch`), or an app allowed to
([an app switches the model](#an-app-switches-the-model-for-apps)). A request that waits during a switch is checked when
it is let go, against the model that runs then.

```json
{"error": {"message": "qwen3.8-27b is not running: this server runs speed (qwen3.8-flash-next). Switching changes the model for everyone: use the Outcrop console, or an app allowed to switch",
           "type": "invalid_request_error", "code": "model_not_loaded"},
 "outcrop": {"running": "speed", "requested": "dense"}}
```

The Anthropic route answers `{"type": "error", "error": {"type": "invalid_request_error", "message": …}}`, the Ollama
routes `{"error": …}`; only the OpenAI-style routes carry `outcrop`.

**`GET /v1/models`** (and `/models`, also on the Ollama port) is answered by the gateway itself, never held during a
switch. `data` lists what answers now: the server's own name (with `alias_of`: the model that runs), the running model's
ID and its preset's aliases, each with `outcrop: {running, preset}`; while no engine runs, only the server's name.
Beside it, `outcrop.available` lists the server's other presets (a request without a token gets `data` alone, without
`outcrop`): apps that list `data` (Open WebUI, LibreChat,
Continue, the OpenAI SDKs, which keep unknown keys on the page object) show nothing that would be refused.

```json
{"object": "list",
 "data": [{"id": "qwen3.8-flash-next", "object": "model", "meta": {"n_ctx": 262144}, "…": "…",
           "outcrop": {"running": true, "preset": "speed"}},
          {"id": "qwen3.8-flash-next:speed", "alias_of": "qwen3.8-flash-next", "…": "…",
           "outcrop": {"running": true, "preset": "speed"}}],
 "outcrop": {"available": [{"id": "qwen3.8-27b", "alias": "qwen3.8-27b:dense", "preset": "dense", "running": false,
                            "context": 262144, "at_once": 1, "can_run": true}, "…"]}}
```

Ollama's `/api/tags` and `/api/ps` list what runs, with the server's own name first (`qwen3.8-flash-next:latest`),
also while the dense model runs.

## An app switches the model, for apps

The server runs one model at a time, for everyone. An app allowed to may switch it, by asking explicitly: a request
that names another model never switches it (it gets a 409, [above](#which-model-answers-for-apps)). `/health` lists
`"switch"` in its `features` on servers that have the call; the status's `you.may_switch` says whether this token may
switch now, and if not why, by the same rules as the call itself.

**Who may.** A token with the `switch` scope (or `admin`), on a server whose owner allows apps to: **Apps may switch the
model** (StartOS's Configure, the console's Settings under "Answers and memory", `outcrop setting app_switch idle`) is
off by default, and while it is off every token is refused. A token gets the scope on the console's Access page ("Switch
the model"), with `outcrop token create NAME --scope inference,switch`, or by pairing: an app asks for it with
`"wants": ["inference", "switch"]`, and the approver sees it on its own line and can leave it out.

**The polite rule.** The switch is refused, not queued, unless at that moment no answer is running or waiting at the
engine (the app's own included) and no other caller has had an answer started in the last 5 minutes (the status's
`conversations.recent.others`). It never cancels anyone's answer and never changes the boot preset: the next start of
Outcrop runs the boot preset again (**Model at start** in StartOS's Configure, the console's Presets page, `outcrop
default`). It cannot be undone by the app either, except by switching back under the same rule.

**`POST /v1/outcrop/switch`** `{"preset": "dense"}`, or `{"model": "qwen3.8-27b"}` (a model's ID means its boot preset
when that runs it, else its first preset; a preset's alias, `qwen3.8-27b:dense`, means that preset; one of the two, not
both). On the API port (`:8080`) and its HTTPS twin, not the Ollama port; a JSON body of 1 KiB at most. It is never held
during a switch and counts against none of the token's own limits; it has its own (below). No row goes in the request
log; the token's last use is noted.

- **202** once the request is written for the console, which runs every switch and takes it within a second:

  ```json
  {"switch": {"to": "dense", "from": "speed", "started_at": 1794019006.2, "estimate_s": 27.5},
   "request": {"id": 12, "state": "waiting"}}
  ```

  `estimate_s` is the median of the last switches to that preset from another one (a restart of it is no switch),
  null before the first. From here the status says the rest: `engine.switch` (phase `waiting` until the console
  takes it, then the console's phases, by `you`),
  `you.switch_request` (`taken`, then `started`; or `refused` with the reason when the console, checking the rules again
  when it takes the request and once more after new requests are held, found that something had changed in that
  second: the hold is let go at once), then `engine.last_switch`. A switch that fails after the preset that ran was
  stopped starts that one again (`failed`; `engine.last_switch.error` says why); when it does, an engine that cannot
  start is given up after its second try (its own start and one automatic restart, which covers a passing failure)
  rather than the service manager's five: on a two-card server, an engine that stops at once is given up about 25 s
  after its start (20 s of that is the restart delay), and the whole failed switch, the old preset loaded again, takes
  about 60–70 s instead of 150. A restart of the same preset, or a start with nothing running before, has nothing to
  fall back on and lets the service manager's retries run. The switch itself takes about 30 s on the two-card servers;
  every conversation then reads its whole prompt again on the new model.
- Every refusal carries `outcrop.reason`, in the OpenAI error format:

  | Status | `outcrop.reason` | When |
  | --- | --- | --- |
  | 403 | `scope` | the token has neither `switch` nor `admin` (`error.code`: `switch_not_allowed`) |
  | 403 | `disabled` | Apps may switch the model is off (`switch_not_allowed`) |
  | 400 | `unknown` | no such preset or model on this server, or neither or both of `preset` and `model` (`invalid_request`) |
  | 400, 413, 408 | `invalid` | not a JSON object, over 1 KiB, or too slow to arrive |
  | 409 | `same` | that preset runs already (`switch_refused`, as every 409 here) |
  | 409 | `not_downloaded`, `boot_only` | its model is not on the disk (`boot_only`: Models to keep is set to only the model that runs). An app never starts a download; a switch in the console does. `presets[].can_run` says so beforehand |
  | 409 | `switching` | a switch is in progress or waits for the console (anyone's), or the server holds new requests; it comes before `same`, `not_downloaded` and `boot_only`, so asking for the preset a switch leaves is refused with it |
  | 409 | `not_ready` | the engine is not running (starting, or stopped) |
  | 409 | `busy` | an answer is running or waiting at the engine, yours included |
  | 409 | `others_recent` | someone else had an answer in the last 5 minutes; `outcrop.others_last_at` is when (unix seconds), `outcrop.retry_at` when the window clears unless they ask again |
  | 429 | `rate` | one switch a token a minute (a refused one does not count), and ten asks a minute; `Retry-After` |
  | 503 | `unavailable` | the server cannot write its database; `Retry-After` |

  ```json
  {"error": {"message": "someone else used this server 2 minutes ago: an app switches the model only when nobody else has used it for 5 minutes, so it does not change under them (the Outcrop console can switch it if they agree)",
             "type": "invalid_request_error", "code": "switch_refused"},
   "outcrop": {"reason": "others_recent", "others_last_at": 1794018880.3, "retry_at": 1794019180.3}}
  ```
- A token without a usable key gets a 401, also while the API is open and with the token-less Ollama option, and so
  does a request that carries a key that is no token beside a valid one.
- Every accepted request is in the audit log (`switch.ask`), and so is what the console did with it (`switch.app`); the
  switch is in the switches table and the audit log (`preset.switch`). All of them name the token by its ID
  (`token:Ab12Cd34`), never by its name; other apps see only `"another app"`.

```sh
curl -s http://YOUR-SERVER.local:8080/v1/outcrop/switch -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"preset": "dense"}'
```

## A token revokes itself, for apps

`DELETE /v1/outcrop/token` on the API's ports, with the app's own token, revokes that token. It is for an app being
removed from a computer (`fieldbook uninstall` uses it), so that it leaves no working token behind. `/health` lists
`"self-revoke"` in its `features` on servers that have it.

**Rules:**
- Any valid token may revoke itself, whatever its scopes. The token's ports and allowed addresses still apply (403).
  Without a usable token it is a 401, also while the API is open and with the token-less Ollama option, and so is a
  request that carries a key that is no token beside a valid one. A request with two different valid keys (one in
  `Authorization`, one in `x-api-key`), of two tokens or the current and an old key of one, is a 400, and nothing is
  revoked.
- It is the revocation `outcrop token revoke NAME` makes: the console and `outcrop token list` show the token revoked,
  and the audit log says that it revoked itself, and from which address. It takes effect at once: the token's requests
  in flight are cancelled, and every later request with it gets a 401, another call to revoke it included.
- Called with an old key of the token, one `outcrop token rotate` replaced (still in its grace, or rotated away a
  moment before), it ends that key alone: the answer says `"secret_only": true`, the audit log has a `token.secret`
  entry, the requests in flight that came with that key are cancelled, and the token and its current key go on
  working. An app removed from the computer a token moved from leaves the new computer's key alone.
- It is answered at once, also during a switch, and counts against none of the token's limits. No row goes in the
  request log; the token's last use is noted.
- If the server cannot write its database, the answer is a 503 with `Retry-After`, and the token keeps working.

```sh
curl -s -X DELETE http://YOUR-SERVER.local:8080/v1/outcrop/token -H "Authorization: Bearer $TOKEN"
```

```json
{"revoked": true, "name": "laptop"}
{"revoked": true, "name": "laptop", "secret_only": true}
```

## Pairing a computer, for apps

An app gets its own token without anyone copying one: it asks the server, someone signed in to the console approves it
by typing four characters from the app's screen, and the token goes straight to the app. Pairing answers only while a
window is open (Connect → **Pair a device** in the console, or `outcrop pair open` on the server), never from a web
page. `/health` lists `"pairing"` in its `features` and says `"pairing": "open"` or `"closed"`, so an app can say "open
pairing in your console first" instead of failing. The rules and what they defend against are in
[SECURITY.md](SECURITY.md#pairing).

**The flow:**

1. `GET /health`. With `"pairing": "closed"`, tell the person to open it (Connect → Pair a device), then ask again.
2. `POST /v1/outcrop/pair` with `{"name": "my-laptop", "wants": ["inference"]}` (`"web"` too for the web tools,
   `"switch"` to [switch the server's model](#an-app-switches-the-model-for-apps)).
   Show the `code` it returns (`WXYZ-4821`) and the time left; keep the `id` and the `secret` to yourself.
3. `POST /v1/outcrop/pair/collect` with `{"id": …, "secret": …}` every `poll_s` seconds (2), from the same address
   (for IPv6, the same /64) and over the same address family. A 202 says it still waits; the 200 carries the token,
   once. Write it where only the user can read it (a 0600 file).

Both are on the API port (`:8080`) and its HTTPS twin, not the Ollama port, and both take a JSON body of 1 KiB at
most. Send no `Origin` and no `Sec-Fetch-Site` header, and a `Host` that is one of the server's names: anything else is
a 403 (a browser cannot pair). No CORS preflight is answered for these paths.

**`POST /v1/outcrop/pair`** `{"name": string, "wants"?: string[]}`: `inference`, `web`, `switch`, each once

- `name`: 1 to 64 letters, digits, spaces or `. _ @ -`, starting with a letter or digit (a token's name). Checked now:
  400 `invalid_name`.
- `wants`: what the token may do; `["inference"]` when left out. Anything but `inference`, `web` and `switch` (`admin`,
  `telemetry`), or one of them twice, is a 400 `invalid_wants`. The approver sees each on its own line and may grant
  less; the collected token's `scopes` say what was granted.
- **201:** `{"id": "pr_…", "code": "WXYZ-4821", "secret": "…", "name": "my-laptop", "wants": ["inference"],
  "expires_at": 1794019600.0, "expires_in": 587, "poll_s": 2}`. `expires_at` is when the window closes, and the request
  with it unless approved by then.
- Every error, with its `error.code`:
  - **400** `invalid_request`: the body is not a JSON object, or `Content-Length` is not a number; `invalid_name`;
    `invalid_wants`.
  - **403** `pairing_closed`: no window is open (judged once the body is in; nothing is stored). `browser_refused`: an
    `Origin` or `Sec-Fetch-Site` header, or a preflight. `host_refused`: no `Host`, or one that is not the server's.
  - **408** `timeout`: the body did not arrive within 30 s.
  - **413** `body_too_large`: over 1 KiB.
  - **429**, with `Retry-After`: `rate_limit_exceeded` (6 asks a minute from one address or IPv6 /64, invalid ones
    included) or `pairing_full` (5 requests already wait in the window, or 3 from this address or /64).
  - **503** `unavailable`: the server cannot write its audit log.

**`POST /v1/outcrop/pair/collect`** `{"id": string, "secret": string}`

- **202** `{"status": "waiting", "expires_at": …, "expires_in": 412, "poll_s": 2}`: not approved yet.
- **200**, once:

  ```json
  {"status": "approved", "token": "lls_Ab12Cd34_…", "token_id": "Ab12Cd34", "name": "my-laptop",
   "scopes": ["inference"], "networks": ["192.168.1.0/24"], "listeners": ["openai"], "expires_at": 1801795200.0,
   "replaced": null,
   "https": {"url": "https://YOUR-SERVER.local:8443", "port": 8443, "ca": "/v1/outcrop/ca.crt",
             "ca_sha256": "3F:A2:…:9C"}}
  ```

  `networks` is where the token works from: the LAN subnet the request came from, or only its address (`/32`, or the
  exact IPv6 address, `/128`: a computer whose IPv6 address changes, by privacy addresses for one, must pair again).
  `listeners: ["openai"]`: the API port and its HTTPS twin, not the Ollama port. `expires_at` is the expiry chosen in
  the console: a duration (90 days) counted from this collection, a date as it is; an hour away at least, or null for a
  token that does not expire. `replaced` names the token this one replaced (revoked now), if the console chose that. `https` is null
  when the server's API has no HTTPS port, or none for the name the computer paired under (an IPv6 address or a VPN's
  on Ubuntu, whose certificate covers neither; behind StartOS a name it publishes no HTTPS port for, such as its
  onion address); its `ca` and `ca_sha256` are null when the server cannot give the CA
  (StartOS without its root: trust StartOS's root CA instead). See [HTTPS for apps](#https-for-apps) for how to use it.
- **410** `{"status": "rejected", "error": {…, "code": "pairing_rejected"}}` or `{"status": "expired", …
  "pairing_expired"}`: rejected in the console, the window closed before approval, or the approved token was not
  collected in its two minutes (it is revoked). Said once, for up to two minutes after; start over from step 1.
- Every other error, with its `error.code`:
  - **404** `not_found`: a wrong secret, an unknown id, another address (for a request approved for its address alone,
    any other address, also in the same /64), or a request already collected; the same answer for each.
  - **403** `pairing_closed`: no window is open and nothing waits to be told or collected. `browser_refused`,
    `host_refused`: as above.
  - **400** `invalid_request`: not a JSON object, or a bad `Content-Length`. **408** `timeout`. **413**
    `body_too_large`.
  - **429** `rate_limit_exceeded`, with `Retry-After`: more than once a second for one request, or more than 120 failed
    collections (404s) a minute from one address or /64. A right collection is never refused by the second limit.
  - **503** `unavailable`: the server cannot write its database; ask again (the approval waits).
- **A 403 or 404 while collecting means start over:** the request is gone. That happens after a restart of the gateway
  (it forgets every request, and revokes any token it had approved), or when the 410 was already given. Ask again from
  step 1.

The approved token is made at approval with an expiry two minutes away, and gets the expiry chosen in the console when
it is collected, counted from then. A token not collected in those two minutes is revoked; so is one the gateway still held when it
restarted. The request and the token's plaintext live only in the gateway's memory, never in a log.

```sh
curl -s http://YOUR-SERVER.local:8080/v1/outcrop/pair -H 'Content-Type: application/json' \
  -d '{"name": "my-laptop", "wants": ["inference"]}'
curl -s http://YOUR-SERVER.local:8080/v1/outcrop/pair/collect -H 'Content-Type: application/json' \
  -d '{"id": "pr_…", "secret": "…"}'
```

## HTTPS for apps

The API answers over HTTPS too: on Ubuntu on the gateway's port 8443 with the console's certificate (its private,
name-constrained CA); on StartOS on the port StartOS assigned to the "OpenAI and Anthropic API (HTTPS)" interface, with
StartOS's certificate. `/health` says where:

```json
"https": {"port": 8443, "ca": "/v1/outcrop/ca.crt"}
```

`https` is null when the API has no HTTPS port, and `ca` is missing when the server cannot serve its CA. `/health`
carries no fingerprint on purpose: it travels over plain HTTP, where it could be changed.

`GET /v1/outcrop/ca.crt` (API port, no token) is the CA certificate that signs the HTTPS port's certificate, PEM
(`application/x-pem-file`): on Ubuntu the console's CA, on StartOS StartOS's root CA. A 404 `no_ca` when there is none
(no HTTPS port, or StartOS did not give its root: then trust StartOS's root CA, downloaded from StartOS itself). The
feature is `"ca"` in `features`.

A certificate fetched over plain HTTP proves nothing by itself. Trust it only once its SHA-256 fingerprint (over the
DER bytes, upper-case hex pairs separated by colons, as `openssl x509 -noout -fingerprint -sha256` prints it) matches one
you got another way: the `https.ca_sha256` of a pairing's answer, the console's Connect page (HTTPS for apps), or
`outcrop console ca` on the server (on StartOS too, where it prints StartOS's root CA and its fingerprint). Never put it in the computer's system store. How far the trust reaches depends
on how you give it: as the CA of your own requests to this server (Node's `ca` option, an agent for this origin), it
is trusted for this server alone; to a Node process as `NODE_EXTRA_CA_CERTS`, it is trusted by that process, and by
whatever inherits its environment, for every name it may sign. The console's CA is name-constrained (critical;
permitted DNS names and addresses of this server only), so that is still this server; StartOS's root CA is not, and
signs for any site. Take an unconstrained CA's fingerprint from the person (the Connect page, `outcrop console ca`,
StartOS), never from a pairing answer alone, and say that it will be trusted beyond this server.

## Where the console is, for apps

`/health` (API and Ollama ports, no token) says where the web console is, so an app can offer "Open Outcrop Console":

```json
"console": "https://YOUR-SERVER.local/"
```

- **On Ubuntu:** `https://`, the name the request came in on (its `Host`, without the port), and the console's own
  HTTPS port, `console.port` in `presets.json` (443, left out): `"https://YOUR-SERVER.local/"`,
  `"https://192.168.1.20/"`, `"https://[fd00::20]/"`.
- **On StartOS:** the port StartOS assigned to the "Web console" interface for that same name, which can change (on
  StartOS 0.4.2.1 every name of an interface has the same port): `"https://YOUR-SERVER.local:49800/"`.
- **Absent** (the key is left out, never null) when the server cannot say: the request's `Host` is missing or is not
  one of the server's names (its `.local` name, its LAN addresses, the names added in its settings; not the address of
  a VPN, tunnel or container bridge it was reached on, which the console's certificate does not cover); on Ubuntu, the
  console has no certificate yet (or runs as the dev console on plain HTTP); on StartOS, StartOS listed no console port
  for that name.

The name is always one of the server's own, never whatever a client put in `Host`. The port in `Host` is never used.
It is not in `features`: an answer that has `console` is the signal.

`console` is a hint, read over plain HTTP like the rest of `/health`. Open it only in the person's own browser and only
when the person asks (a button they press, or a prompt they confirm), never with the app's token, and accept it only
when its host is the name the person gave the app (the same rule as for an HTTPS address). Ask `/health` again rather
than keeping an old answer: on StartOS the port can change.

**On StartOS only,** `/health` also says where StartOS's own interface (its dashboard) is, so an app can offer "Open
StartOS", useful when Outcrop itself does not answer:

```json
"startos": "https://YOUR-SERVER.local/"
```

It is `https://`, the name the request came in on, and `/` (an IPv6 address in brackets: `"https://[fd00::20]/"`), and
only for the server's own `.local` name or one of its private IP addresses as StartOS lists them for Outcrop's console.
It is left out (never null) on Ubuntu, for any other name (a domain, a Tor address, a public address), and for a `Host`
that is missing or not the server's, as for `console`. The StartOS SDK does not expose that address to a service; it
is the dashboard on port 443 of the server's own `.local` name and addresses, checked on StartOS 0.4.2.1 for the
`.local` name, a private IPv4 address and a ULA IPv6 address. It is not in `features` either: an answer that has `startos` is the
signal. Treat it as the same kind of hint as `console`: open it only in the person's browser, when they ask, and only on
the name the person gave the app.

## Thinking controls on Strata

What changes how the model thinks, as **measured** on the real engine (Strata 0.1.57) through the gateway, not as
documented by Strata, which does not document these. Other engines (the dense preset's llama.cpp) differ.

- **On or off:** `"chat_template_kwargs": {"enable_thinking": false}` turns thinking off for a request, `true` on. A
  top-level `"enable_thinking"` is ignored.
- **How hard, per request:** `"reasoning_effort"` at the top level or inside `chat_template_kwargs`, with `low`,
  `medium` or `xhigh`; `high` is taken as `xhigh` and `max` as `xhigh`, and `minimal` or `none` turn thinking off. It
  only adds a sentence to the system prompt. `low` shortens the reasoning modestly; `medium` reasons about as long as
  `xhigh`. Because it changes the prompt, every change of effort within a conversation makes the engine read the whole
  prompt again (no cache reuse for that turn): keep one effort for a conversation.
- **A cap:** `"thinking_budget_tokens"` at the top level caps the reasoning without touching the prompt, so the cache is
  kept. Small budgets cost accuracy. `thinking_budget` and `thinking_token_budget` are ignored.
- **The default:** with none of these, the reasoning appears to stop at about `max_tokens − 1024`.

```json
{"model": "qwen3.8-flash-next", "max_tokens": 8192, "reasoning_effort": "low",
 "chat_template_kwargs": {"enable_thinking": true}, "thinking_budget_tokens": 2048,
 "messages": [{"role": "user", "content": "…"}]}
```

**DeepSeek-V4.1-Flash** (the GB10's `deepseek` preset) thinks by default too: `"reasoning_effort": "none"` or
`"chat_template_kwargs": {"enable_thinking": false}` turn it off, and `low`, `medium`, `high` and `max` set how hard (on
short checked questions low and high reasoned about as long, and every mode answered correctly). Tool calls come back
as real calls, and pictures are read by the engine's own encoder.

## The dev stack

`cd console && uv run python dev.py --fresh` (or `.venv/bin/python dev.py --fresh`) runs everything without a GPU or
the internet:

- **The fake model writes Markdown.** Answers include a heading, a list, a table, code and math, with thinking first,
  at 40 tok/s.
- **It searches on its own.** When a question contains *latest, today, news, current, price, weather, search, look up,
  this week* or *recent*, and the chat's 🌐 is on, it calls `web_search`, opens the first result, then answers with
  citations [1] and [2].
- **Search and pages are fake.** A fake SearXNG and a fake page fetcher make the results up.
- **Titles arrive a few seconds after the first answer.**
- **Calls on cue.** `[[call web_search {"query": "x"}]]` in a question makes the fake call exactly that, which is
  useful for e2e tests. `hxxps://` in such a call becomes `https://` without counting as a link you wrote.
