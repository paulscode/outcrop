# Hardware profiles

Outcrop is made for a class of budget, upgradable machines: a used 24 GB Maxwell card (the Quadro M6000) in a
workstation or server with 32 GB of RAM or more. The same model runs differently with 32 GB than with 256 GB: what fits
in RAM, which packs are worth downloading, how much RAM the caches may take. A **hardware profile** holds those choices.

`./setup.sh` reads the GPU and the RAM, suggests a profile, and makes `~/.outcrop/presets.json` from it. Everything
after that (the engine, the gateway, the console) reads presets.json.

```sh
outcrop profile                 # this machine's GPU, RAM and disk, and the profile that fits
outcrop profile list            # all profiles, with the ones that fit marked
outcrop profile show m6000-32g  # what a profile offers and why
outcrop profile diff m6000-64g  # what applying it would change in presets.json
outcrop profile apply m6000-64g # do it (the old presets.json is kept as a .bak copy)
```

## The profiles

| Profile | RAM | Packs | Boot default | Tested |
| --- | --- | --- | --- | --- |
| `m6000-32g` | 24 to 47 GB | Q2_0, IQ3_XXS, Qwen4-35B-A3B | `speed` | yes, on a 32 GB machine (2026-11-23) |
| `m6000-64g` | 48 to 95 GB | Q2_0, IQ3_XXS, IQ3_S, Qwen4-35B-A3B | `balanced` | yes, with RAM held to 64 GB (2026-11-18) |
| `m6000-128g` | 96 to 191 GB | Q2_0, IQ3_XXS, IQ3_S, Qwen4-35B-A3B, and the 1M-token presets | `quality` | yes, under StartOS (2026-11-24) |
| `m6000-256g` | 192 GB and more | as 128g, with a bigger conversation cache | `quality` | the reference system ([FINDINGS.md](FINDINGS.md)) |
| `gb10-128g` | 110 to 139 GB, unified | IQ3_S, and DeepSeek-V4.1-Flash | `quality` (262K context) | yes, on an ASUS Ascent GX10 under StartOS (2026-11-22; `deepseek` 2026-12-10) |
| `m6000x2-32g` | two cards, 24 to 47 GB | as `m6000-32g`, and the dense Qwen3.8-27B | `speed` | yes, under StartOS (2026-11-25) |
| `m6000x2-64g` | two cards, 48 to 95 GB | as `m6000-64g`, and the dense Qwen3.8-27B | `balanced` | yes, under StartOS (2026-11-25) |
| `m6000x2-128g` | two cards, 96 to 191 GB | as `m6000-128g`, and the dense Qwen3.8-27B | `quality` | yes, under StartOS (2026-11-25) |

Each profile's `"tested"` field says on what machine and when it was checked; `null` means not yet. The Tesla M40 24 GB
is the same chip as the M6000 and is listed as similar: setup suggests the matching profile with a note that it has not
been tested on that card.

The GB10 (DGX Spark, ASUS Ascent GX10) is a different kind of machine: an Arm CPU and the GPU share one 128 GB memory.
Its profile runs Strata's own Spark settings, with the experts read in place from the model file (`ram_mode: mmap`) and
no second copy for the CPU. Only IQ3_S is offered, because the other packs' CPU kernels are x86-only.

**The deepseek preset.** The GB10 also offers `deepseek`: DeepSeek-V4.1-Flash, a much larger mixture of experts (763B
parameters, about 15B working on each word) at ISTA-DASLab's 2.00 bits/weight, through Strata's own DeepSeek engine
(`strata-dsv41`, run by the same Strata server). Its experts (132 GB) are more than the memory: the engine keeps the
most used 106 GB in the GPU's share and reads the rest from the files in place, and its 110.6 GB Engram table (a lookup
the model makes on two of its layers) stays on the disk. DSpark drafts, five experts a word (six is about 8% slower),
pictures with its own encoder, 131,072 tokens of context. Measured on an ASUS Ascent GX10 ([FINDINGS.md](FINDINGS.md)):
16 to 34 tok/s once warm (the first answers after a start 11 to 24), short prompts read at about 390 tok/s, at or above
the top of what llama.cpp with tandem.cpp's patches measured on the same machine (16 to 23 tok/s, 63 tok/s for a
prompt); long prompts read far more slowly than the quality preset's (160 tok/s at 23K tokens, 95 to 110 at 46K to 87K;
[FINDINGS.md](FINDINGS.md)).
It takes the whole memory, so it runs alone like every preset, and starts in about 80 seconds. Its pack (`dsv41-iq2`)
is a 242 GB download, made when the preset is first switched to ("Models to keep" below).

What changes with RAM, and why:

- **Which packs.** A pack runs fastest when every expert stays pinned in RAM ("full" mode). That needs about 42 GiB free
  for Q2_0, 50 for IQ3_XXS and 57 for IQ3_S. With less, the engine keeps the most used experts in RAM and reads the
  rest from the model file ("low-RAM" mode): Q2_0 holds its speed there, IQ3_XXS slows down as other programs take RAM,
  and IQ3_S is not worth it. The mode is chosen each time a preset starts, from the RAM free at that moment.
- **Reading the rest.** Every M6000 profile asks for a missed expert's slices together (`STRATA_FETCH_WILLNEED`, engine
  patch 0008) and sends the look-ahead's read hints for the top three ranks only (`STRATA_LOOKAHEAD_K=3`); the 32 GB
  profile's `balanced` preset also keeps a 131,072-token context, whose smaller attention cache leaves 1.7 GiB more for
  experts. Measured with 32 GB: about 60% and 77% less read from the disk, `balanced` 7-8% faster (11% on a disk capped
  at 0.5 GB/s), `speed` as fast as before. With 64 GB: no change while every expert is in RAM, and half the reads at the
  same speed when other programs push `quality` into the low-RAM mode ([FINDINGS.md](FINDINGS.md), the last sections).
  The context limit is also a setting (`outcrop setting context`, the console's Settings page, Configure on StartOS).
- **The conversation cache.** Strata parks recent conversations in RAM, so returning to a long one (or an agent
  switching between its helpers) does not read the whole prompt again. 2 parked conversations in 4 GiB at 32 and 64 GB
  (8 GiB for `speed` at 64 GB, whose experts take the least RAM: two parked conversations of 99K tokens fit, so three
  long ones take turns without a re-read), up to 16 in 48 GiB on the reference system.
- **The 1M-token presets.** Beyond 262K tokens of context, the attention cache past what stays in VRAM is pinned in RAM:
  about 12 GiB at a million tokens, on top of the experts. Only the 128g and 256g profiles offer them.

## Two cards

With two M6000s (or M40s), the `m6000x2-` profiles run every preset on both: Strata's layer split, about half the
layers on each card with its own expert cache and attention cache, and `--pipeline-windows 2`, which starts the next
step on the first card while the second checks the drafts. The cards hand over through RAM, so a direct link between
them is not needed. Measured on one machine ([FINDINGS.md](FINDINGS.md)): with 32 GB the second card is mostly a second
expert cache (`balanced` 13 to 45% faster, the disk no longer read while answering); with every RAM size, prompts of
16K tokens and more are read 34 to 86% faster and code and documents are answered up to 45% faster, while free-form
writing gains little (0 to 13%). There is no two-card profile for 192 GB and more yet: such a machine is offered the one-card
`m6000-256g`, and keeps its two-card profile until it is applied. A preset can name its cards itself (`"gpu": [0]` runs it on the first card alone).

**The dense preset.** The two-card profiles also offer `dense`: Qwen3.8-27B, a dense model (all 27B parameters work on
every token), at Q8_0, run by llama.cpp's server instead of Strata, with both cards on every layer (its tensor split,
over NCCL with peer-to-peer off) and its MTP draft layer guessing 3 tokens a step. Measured on two M6000s: 28.1 / 34.8 /
22.0 / 28.6 tok/s (chat / code / story / 4K document; 23.9 / 28.2 / 18.1 / 26.1 before llama.cpp's Maxwell patches), the model's full 262K context, and little system RAM, since it
all lives on the cards: up to 8 GiB for llama.cpp's prompt cache (`--cache-ram 8192`, its default), which keeps the
prompts of conversations that left the slot and brings one back in about a second; but long prompts read at 62 to 121 tok/s, 3 to 5 times slower than the Flash-Next presets
([FINDINGS.md](FINDINGS.md)). Its pack (`dense-q8`, about 30 GiB with the draft layer) downloads when the preset is first switched to ("Models to keep" below). The
setting **Dense model: conversations at once** (`dense_slots`) chooses one conversation with drafts (the default) or four
at once without them (about 33 tok/s together, 32,768 tokens each). `lib/llama_adapter.py` sits in front of llama.cpp
and gives the gateway and the console what Strata gives them, and the Overview then shows the draft lane, the two
cards and the context depth instead of the memory strata. It was measured on StartOS, whose image carries NCCL; on
Ubuntu, `./setup.sh` builds llama.cpp's server against the CUDA toolkit installed there, and a toolkit without NCCL (the
runfile's) gives a server whose tensor split was not tested: install NCCL (`libnccl2`, `libnccl-dev`) before setup to
match what was measured.

**The qwen4 preset.** Every M6000 profile, one card and 32 GB upward, also offers `qwen4`: Qwen4-35B-A3B, a mixture of
experts (35B parameters, about 3.8B working on each token), at unsloth's UD-IQ4_XS, through the same llama.cpp server
and adapter as the dense preset, with drafts of 2 from the MTP head in the model's own file. Measured on one M6000
([FINDINGS.md](FINDINGS.md)): 48.8 / 52.2 / 36.2 / 47.8 tok/s (chat / code / story / 4K document), faster than every
Flash-Next preset on that card, and in a set of machine-checked tasks it reached a correct answer three to four times
sooner; but 131,072 tokens of context (all that fits beside it on the card) and long prompts read more slowly (109 tok/s
at 120K tokens, where Flash-Next reads about 170). On the one-card profiles it runs on the first card (`"gpu": [0]`); on
the two-card ones on both, each with its half of the layers (`"split": "layer"`; the dense preset's tensor split is the
default), which measured as fast as one card, read prompts faster than the tensor split, and fits its full 262,144
tokens. Its 11.5 GB n-gram table (the engram) stays off the card, read from
the disk through the page cache as it is needed, which cost nothing measurable from an NVMe; so it needs little RAM, up to
8 GiB for llama.cpp's prompt cache as with the dense preset. Its pack (`qwen4-iq4`, about 33 GB) downloads when the
preset is first switched to. Thinking is on by default at the template's reasoning effort (high); a request can set
`chat_template_kwargs: {"reasoning_effort": "low"}` (or xhigh, or off), and `enable_thinking: false` turns it off. Low
answered every one of the checked tasks, in about two thirds of high's time.

## When the hardware changes

presets.json keeps the profile it was made from until one is applied again, so adding RAM changes nothing by itself.
`outcrop profile` shows the profile that fits now beside the one presets.json came from, and the console raises an
alert (the **hardware** rule, on Telegram too) when they differ: with more RAM, a second card or another GPU it names
the profile to apply (`outcrop profile apply NAME`; a pack it adds downloads when its preset is first switched to, or with `./setup.sh` when Models to keep is `all`); with less RAM it says so as an
error, since a profile made for more RAM, or for two cards, can promise more than fits. On StartOS, the move to a smaller profile is made
by itself before every start, and the **Update hardware settings** action takes a bigger one ([STARTOS.md](STARTOS.md)).
[FINDINGS.md](FINDINGS.md) has what each RAM size gave on one server.

## Models to keep

The setting **Models to keep** (`outcrop setting packs ...`, the console's Settings page, Configure on StartOS) says which
model packs stay on the disk:

- `lazy` (the default): the install downloads the boot preset's pack; a switch to another preset (the console's Presets page or
  `outcrop switch`) downloads its pack first, as the unit `outcrop-download@PRESET`, while the running model keeps
  answering, then switches. What is downloaded stays. A download the disk cannot hold (with 10 GB to spare) is refused,
  naming the kept packs that could be removed (`outcrop models remove PACK`, the Presets page).
- `one`: only the running preset's pack. A switch downloads the new pack beside it when the disk holds both (then
  deletes the old one), else stops the running preset and deletes its pack first; the preset switched to becomes the
  boot preset. About 120 GB for `speed`'s instead of 245 GB for the 32 GB profile's.
- `all`: every pack of the profile. On StartOS they download in the background after the boot preset starts, as far as
  the disk holds them; on Ubuntu `./setup.sh` downloads them. A disk too small for all of them at the install moves the
  setting to `lazy`, with a notice.

An app's switch (the `switch` scope), a schedule's or Telegram's `/switch` never starts a download: it is refused, the app's with `not_downloaded` (`boot_only` with Models to keep at `one`). `outcrop models`
shows the packs, their sizes, the free disk and a download under way; `outcrop models cancel` stops it (switching to
the preset again resumes it).

## What a profile file holds

A profile is a JSON file in [profiles/](../profiles/): a presets.json template, plus a `"profile"` block about the
profile itself.

```json
{
  "profile": {
    "name": "m6000-32g",
    "extends": "m6000-base",
    "title": "Quadro M6000 24 GB with 32 GB of RAM",
    "match": {"gpus": ["Quadro M6000 24GB"], "similar_gpus": ["Tesla M40 24GB"], "vram_mib_min": 23000, "ram_gib": [24, 48]},
    "packs": ["q2_0", "iq3_xxs"],
    "default_preset": "speed",
    "tested": "when and on what",
    "notes": ["shown by outcrop profile show and ./setup.sh"]
  },
  "common": {"args": ["--adapt-async 1", "--conversation-cache-mib 4096", "--conversation-cache-slots 2"]},
  "presets": {
    "speed": {"description": "...", "pack": "q2_0", "context": 262144}
  }
}
```

**The profile block:**

| Field | Meaning |
| --- | --- |
| `name` | The file's name without `.json` |
| `extends` | Another profile this one builds on. Objects merge key by key; anything else (lists, numbers, strings) is replaced; `null` removes a key |
| `abstract` | `true` for a profile that is only for extending (`m6000-base`): never suggested or applied |
| `title`, `about`, `notes` | Shown by `outcrop profile show` and `./setup.sh` |
| `match.gpus` | GPU names as `nvidia-smi` prints them, that the profile was made for |
| `match.similar_gpus` | GPUs of the same family: suggested with a "not tested on this card" note |
| `match.vram_mib_min` | Less VRAM than this and the profile does not fit |
| `match.ram_gib` | `[low, high)`: the RAM sizes the profile is for, in GiB as the system reports it |
| `match.arch` | CPU architectures, as `uname -m` prints them (`aarch64`); any when absent |
| `match.memory` | `discrete` (the default: the GPU has its own VRAM) or `unified` (one memory for both, as on a GB10) |
| `match.gpu_count` | How many of those cards the profile runs on (default 1). With two, the profile is preferred over the one-card profile of the same RAM, and its presets run on the first two matching cards: `common.gpu` (their numbers) and `common.gpu_uuids` (their UUIDs, which choose the cards at every start, since numbers shift when a card is added), both set when the profile is applied. To run one preset on one card, give it its own `"gpu"` |
| `packs` | The model packs setup downloads and prepares: `q2_0`, `iq3_xxs`, `iq3_s`, `iq2_xs` (Flash-Next), `dense-q8`, `qwen4-iq4`, `dsv41-iq2` |
| `default_preset` | The preset started at boot |
| `tested` | When and on what machine it was checked, or `null` |
| `reading_tok_s` | How fast it reads prompts (tokens a second, measured at 4K): the Overview estimates a prompt's progress from it until the server has learned its own speed from its requests. A preset may give its own |

**Everything else is presets.json:**

| Section | Holds |
| --- | --- |
| `server` | Where Strata listens (loopback behind the gateway), the model name apps see (`model_id`: every preset answers to it; a dense model also has its own, `qwen3.8-27b`) |
| `gateway` | The API gateway's ports and limits |
| `console` | The console's ports |
| `engine` | The engine binary in `~/.outcrop/bin` |
| `common` | `q8_dense` (`false` skips the CPU's Q8 copy of the dense weights, which a unified-memory machine does not use), `ram_mode`, `env` (engine switches, `STRATA_*` and a few thread settings only) and `args` (engine flags) for every preset; `vision` (`cpu`, `gpu` or `off`; `gpu` needs a CUDA build of the encoder, as on the GB10) and `vision_cfg` (`max_tokens`, `threads`, and `elastic`: `false` keeps a GPU encoder loaded instead of starting it with the first picture) |
| `presets` | One entry per preset: `description`, `pack`, `context`, for a dense model `engine` (`llama-server`), `drafts` (draft tokens a step, 0 for none) and `depth` (its measured speed at depth, for the Overview), and optionally
`conversation_cost` (`{"base_mib", "kib_per_token"}`: what one conversation kept ready takes of the engine's cache, in
place of its pack's figure in `lib/profiles.py` `CONVERSATION_COST`; the status reports it, docs/CHAT-API.md), `rope` (`{"scaling": "yarn", "scale": 4}`), `kv`, `kv_resident`, `ram_mode` (`auto`, `full`, `resident`, `mmap`), `expert_cache`, `prefill`, `mtp`, `spec`, `env`, `args`, `drop_env`, `engine`, `vision`, `gpu` (the cards to run on, as nvidia-smi numbers them: `[0, 1]` is Strata's layer split across two, [docs/MULTI_GPU.md](https://github.com/Niko1221/Strata/blob/main/docs/MULTI_GPU.md); without it the engine runs on the card the profile matched), and the server options `parallel`, `sampling`, `reasoning_effort`, `max_tokens`, `idle_unload_s` |

When a profile is applied, the `server`, `gateway` and `console` sections of an existing presets.json are kept: those are
this machine's network choices, not the profile's.

The engine refuses settings that could make it run another program or load a library: environment variables other than
the engine's own switches, and flag values with paths in them. The console's preset editor applies the same rules.

## A profile for your machine

A different amount of RAM, another card from the same family, a different disk: if a profile almost fits, a new one is
usually a short file that extends `m6000-base` or one of the RAM profiles.

1. Copy the closest profile to `profiles/<gpu>-<ram>.json` and change its `name`, `title` and `match`.
2. Change what your machine needs: packs, presets, the conversation cache in `common.args`, contexts.
3. `outcrop profile show NAME` and `outcrop profile diff NAME` check it reads as you mean; `outcrop profile apply NAME`
   and `outcrop restart` try it.
4. Measure: `outcrop bench` (decode speed) and `outcrop test` (answer quality) on each preset, and a few real requests.
5. Set `tested` to what you ran it on, and send a pull request with the numbers ([CONTRIBUTING.md](../CONTRIBUTING.md)).

A different GPU family (another architecture, other VRAM sizes) needs more: the engine is built for Maxwell (`sm_52`)
with patches in [patches/](../patches/), and the engine switches in `m6000-base` were chosen by measurement on that
card. Open an issue first; it is very welcome.
