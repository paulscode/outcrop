# Findings: measurements on the reference system

What was measured while setting up the reference system (2026-11-06 and after), and why its presets are what they are.
The reference system is an AMD EPYC with 236 GiB of RAM and a Quadro M6000 24GB at PCIe Gen3 x16: the `m6000-256g`
profile. Profiles for smaller machines are in [PROFILES.md](PROFILES.md). Earlier work ran on an earlier test machine with
the same card and 32 or 64 GB of RAM; this file records what differs here and what was measured again.

## The machine

| Item | Value | Earlier test machine (same card) |
| --- | --- | --- |
| GPU | Quadro M6000 24GB, Maxwell sm_52, 1,152 MHz top clock (VBIOS-locked), 250 W | Same card model |
| PCIe | Gen3 **x16**; the engine's probe measured 10.8 to 13.1 GB/s host to device | x8, 6.5 GB/s |
| CPU | 128 vCPUs: EPYC 7742, 64 cores x 2 threads, 4 NUMA nodes of 32 vCPUs (KVM guest) | 16 vCPUs |
| RAM | 236 GiB, about 59 GiB per NUMA node | 32 or 64 GB |
| Disk | 2 TB QEMU disk, not flagged rotational, read-ahead 128 KiB. **Sustained writes about 100 MB/s**, so downloads and the Q8 copies were disk-bound | Flagged rotational, 8 MiB read-ahead |
| Software | Zorin OS 18.1, kernel 7.0.0-42, driver 580.178.04; CUDA 12.9.1 added at /usr/local/cuda-12.9 (12.6 stays the system default) | Same OS, kernel, driver |

Two quirks carried over from the VM host:

- **CMA-flagged memory with no CMA area** (`CmaTotal` 0, `CmaFree` 15.8 GiB). Pinned memory cannot live there. At 236 GiB it no
  longer matters: everything the largest preset pins fits with room to spare.
- **The remote desktop uses the GPU.** While someone is connected over RDP, `gnome-remote-desktop-daemon` takes 14 to 20% of the
  GPU's SM time and `gnome-shell` 2 to 8% (`nvidia-smi pmon`), and the desktop holds about 300 MiB of VRAM. The numbers below
  were taken with an RDP session open, except the second run in "Final presets, through the service": measured again with
  nobody connected, decode was 7 to 15% faster.

## Software choices

- **Strata v0.2.11** (commit c3b3f50, engine 0.1.57), released 2026-11-05, with six sm_52 patches from the earlier work on the same card
  rebased onto it. All six applied without conflicts; upstream's changes in the same files (a BF16-as-Q8_0 fallback, a
  head-in-host-memory fallback, AMD barriers, Q5_0 rounding) do not touch the paths the patches add. Upstream still has no
  Maxwell support of its own. The patches are in `patches/`. Three more (0007-0009, 2026-11-23) are for the low-RAM mode
  of the 32 GB machines: see the last section.
- **CUDA 12.9.1**, the last toolkit that compiles for Maxwell. Its runfile repoints `/usr/local/cuda` and adds itself to the
  loader path; `setup/install.sh` gives both back, and the engine finds 12.9 through its RUNPATH.
- **llama.cpp at Strata's pin (3cf0325)** with the dp4a-to-VMAD patch. GitHub's archive download stalled on this network (as
  on the earlier test machine); a shallow `git fetch` of the one commit worked at once.
- **DFlash2**, Strata's newer default drafter, is built only for CUDA 8.6 and newer, so this card keeps the MTP drafter.
- **Pictures** run on the CPU encoder (`strata-vision`, built native for this EPYC). It takes no VRAM, which the experts need.

## What the engine chose by itself here

From the engine log at start (`outcrop logs`):

- **The n-gram table is locked in RAM** (`--ple-io ram`, chosen by the residency policy because 216+ GiB were free): no disk
  read sits on the token path.
- **Every routed expert is pinned in RAM** (the full arena), as on the earlier test machine at 64 GB.
- **32 CPU pool workers**, one per physical core on vCPUs 2 to 64, the host thread on vCPU 0. That spans three NUMA nodes. The
  engine's NUMA split supports exactly two nodes, so it stays off.
- **PCIe share 0.10**: the CPU takes most missed experts rather than the link.

## Context: 262,144 tokens costs almost nothing, and a million costs 10% of the expert cache

The KV cache keeps 32,768 cells per attention layer in VRAM and streams the rest from RAM (`--kv-resident 32768`), so the context
mostly costs RAM, of which there is plenty. On the plain Q2_0 pack, raising the context from 32K to 262K took the VRAM expert
cache from 13,835 to 13,528 slots (2%).

`bench/plans/r3-context.json` on the quality pack (IQ3_S, tuned), one round, greedy, median of 3. Decode in tokens/s, then the
prompt speed of the 4K and 16K documents:

| Context | Expert slots in VRAM | Chat | Code | Story | 4K doc | 16K doc | 4K prompt | 16K prompt |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 131,072 | 8,280 | 36.2 | 40.7 | 30.2 | 36.1 | 34.9 | 176 | 194 |
| 262,144 (the trained maximum) | 8,167 | 34.4 | 37.5 | 29.5 | 34.2 | 35.0 | 177 | 195 |
| 1,048,576 (YaRN x4) | 7,450 | 35.9 | 38.9 | 27.6 | 34.9 | 34.3 | 176 | 195 |

The 262K row is 2 to 8% lower on short answers, more than its 1.4% smaller cache explains, and the 1M row with 10% fewer slots is
not lower. So the gaps are mostly run-to-run noise (3 to 10% per case here). The presets use the full 262,144 tokens, and each
has a `-1m` twin. YaRN changes the model slightly at every length (Strata's own setup turns it on only past 262K), so the
`-1m` presets are for when the extra length is needed.

## Strata 0.2.11 against the earlier pin: the same speed

`bench/plans/r1-engine.json`: the Q2_0 pack with the tuned settings (Q8_0 dense planes, mode 8 experts, F32 dense, English draft
vocabulary, async adaptive tier) at 128K context, the two engines interleaved over two rounds. Greedy, thinking off, 256 tokens,
median of 3. Decode in tokens/s; the last column is the 4K prompt.

| Engine | Round | Chat | Code | Story | 4K doc | 4K prompt |
| --- | --- | --- | --- | --- | --- | --- |
| Earlier pin (c62d5e3, engine 0.1.55) + patches | 1 | 41.7 | 44.4 | 33.8 | 41.2 | 191 |
| Strata 0.2.11 (engine 0.1.57) + patches | 1 | 40.4 | 45.3 | 31.5 | 38.2 | 179 |
| Earlier pin | 2 | 39.1 | 44.1 | 30.3 | 38.2 | 179 |
| Strata 0.2.11 | 2 | 37.7 | 43.6 | 31.7 | 36.0 | 178 |

From the engine's decode timing, a verify window took 65.5 ms on the pin and 66.3 ms on 0.2.11 (1%), with 2.62 and 2.65 tokens
accepted per window: the same within noise. 0.2.11 is the one used, for its server fixes (streamed tool calls, penalties counting
only the reply, stream timeouts, replica hand-over) and so the patches sit on current upstream. Both rounds ran with the RDP
session open; the second round of each was slower than the first as the card heated to 81 C.

Against the earlier test machine's 64 GB result for the same pack (42.1 / 48.3 / 35.4 / 43.4, 4K prompt 199), these are 2 to 10% lower.
The likely cause is the RDP session's share of the GPU (14 to 20% of SM time), since decode is GPU-bound: of a 55 to 66 ms window,
47 to 55 ms is spent waiting on the GPU, 0.5 to 3.6 ms on CPU experts and about 5 ms on the draft.

## Decode is GPU-bound, so the CPU pool was left at its default

With every expert pinned in RAM and 95 to 99% of expert reads hitting VRAM, the CPU computes 0.2 to 3 experts per layer and
window. That is at most 5% of a window, so no pool setting can move decode by more than a few percent.

The pool plan (`bench/plans/followup-pool.json`) ran headless on 2026-11-06 at 16:37, on `quality`, median of 3, 256 tokens:

| Arm | Chat | Code | Story | 4K doc | 4K prompt |
| --- | --- | --- | --- | --- | --- |
| 32 workers (default) | 38.5 | 42.1 | 31.7 | 39.2 | 196 |
| 16 workers | 38.2 | 41.2 | 31.9 | 39.1 | 193 |
| 8 workers | 38.0 | 40.4 | 30.4 | 38.4 | 194 |
| 31 workers on two NUMA nodes | 38.8 | 42.1 | 31.5 | 39.4 | 195 |
| `--aux-cpus auto` | 36.7 | 42.5 | 31.8 | 39.4 | 193 |

Every arm is within about 2% of the default except 8 workers (2 to 4% slower) and `--aux-cpus auto` on chat (5% slower, but
best on code, so likely noise). Nothing beats the default by more than run-to-run noise, so presets.json is unchanged. If the CPU
is ever wanted for other work, 16 workers costs about 1%.

## Final presets, through the service

`bench/validate.sh` switched the real service (`outcrop switch`) to each preset and ran the answer gate (`qualgate.py`, 6
checks including a 4K needle), the API check (`apitest.py --fast` against the LAN address: OpenAI chat plain, streamed and with a
tool call, Responses, Anthropic Messages, and the Ollama bridge's tags, chat and generate) and `quickbench.py` (greedy, thinking
off, 256 tokens, median of 3). All at 262,144 tokens of context with pictures on. It ran twice on 2026-11-06: at 14:13 with an
RDP session open, and at 15:54 over SSH after a reboot, with only the GDM greeter on the desktop.

Headless, 15:54 (the numbers in README.md):

| Preset | Switch time | Experts in VRAM | Answer gate | APIs | Chat | Code | Story | 4K doc | 4K prompt | First token, short prompt |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| speed (Q2_0) | 61 s | 12,301 | 6 of 6 | 11 of 11 | 43.2 | 48.9 | 33.0 | 42.4 | 199 | 1.1 to 1.3 s |
| balanced (IQ3_XXS) | 66 s | 9,736 | 6 of 6 | 11 of 11 | 37.8 | 43.6 | 31.6 | 40.0 | 193 | 1.2 to 1.5 s |
| quality (IQ3_S) | 64 s | 8,310 | 6 of 6 | 11 of 11 | 37.1 | 42.1 | 31.2 | 40.4 | 193 | 1.2 to 1.4 s |

With the RDP session open, 14:13:

| Preset | Switch time | Experts in VRAM | Answer gate | APIs | Chat | Code | Story | 4K doc | 4K prompt | First token, short prompt |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| speed (Q2_0) | 32 s | 12,082 | 6 of 6 | 11 of 11 | 38.6 | 44.1 | 29.4 | 38.8 | 180 | 1.2 to 1.5 s |
| balanced (IQ3_XXS) | 37 s | 9,563 | 6 of 6 | 11 of 11 | 34.3 | 38.0 | 28.7 | 36.4 | 178 | 1.3 to 1.6 s |
| quality (IQ3_S) | 42 s | 8,161 | 6 of 6 | 11 of 11 | 34.6 | 37.5 | 29.0 | 35.6 | 177 | 1.3 to 1.6 s |

Without the RDP session:

- Decode was 7 to 15% faster and the 4K prompt 8 to 11% faster.
- Each preset had about 2% more expert slots: the logged-in desktop held about 300 MiB of VRAM, while the greeter holds 10 MiB.
- Switches were slower headless: 61 to 66 s, against 32 to 42 s with the session open. Stopping the previous engine took 11 to 14 s. From start to "experts loaded"
  took 39 to 46 s for every preset, whether the engine reported its expert copy at 5.6 GiB/s (`speed` and `balanced`, loaded for
  the first time since the reboot) or at 20.9 GiB/s (`quality`, whose pack was still in the page cache). So the expert copy is
  not where the time goes, and a cold page cache does not explain the difference. Not investigated further.
- `quality` and `balanced` stay level within noise.
- The full API check from another computer on the LAN (`apitest.py --host` with the server's address) passed 13 of 13.
- After the reboot, `quality` started by itself and answered 68 s after its unit started.

Earlier, with the plumbing preset, the full API check (13 of 13, adding a thinking answer and a picture read by the CPU encoder)
and the official `ollama`, `openai` and `anthropic` Python clients all worked against the LAN address, including Ollama tool
calls with a tool-result turn.

With `quality` loaded the machine had 90 GiB of RAM in use and 145 GiB available. Switches are quick because the packs stay in
the page cache; after a reboot the first start reads the pack and the n-gram table from disk.

## The 1M presets start and answer

Start checks through the service, then the answer gate (2026-11-06):

| Preset | Experts in VRAM (base preset) | Answer gate |
| --- | --- | --- |
| speed-1m | 11,018 (12,082) | 6 of 6 |
| balanced-1m | 8,720 (9,563) | 6 of 6 |
| quality-1m | 7,449 (8,163) | 6 of 6 |

At 1,048,576 tokens the KV cache past the 32K kept in VRAM takes 12.4 GiB of pinned RAM.

## Long context past 262K: needles found at 500K and 1M tokens

`bench/longctx.py` on `quality-1m` (YaRN x4), headless, greedy, thinking off, run unattended on 2026-11-06,
with the 250K run on `quality` for comparison:

| Preset | Prompt | Depth | Read in | Prompt speed | Answer | Decode after it | KV reads from VRAM |
| --- | --- | --- | --- | --- | --- | --- | --- |
| quality | 249,745 | 60% | 24.8 min | 167.6 tok/s | `SAFFRON-800`, correct | 18.9 tok/s | 78% |
| quality-1m | 499,371 | 30% | 52.5 min | 158.5 tok/s | `AMBER-777`, correct | 26.2 tok/s | 74% |
| quality-1m | 998,789 | 70% | 2 h 12 min | 123.8 tok/s | `COBALT-799`, correct | 20.6 tok/s | 76% |

So the `-1m` presets do retrieve across their whole window. Plan on about an hour per 500K tokens and over two hours for a million;
the prompt rate falls as the context grows because each chunk attends over more KV, a quarter of it streamed from RAM. After the
500K prompt the engine parked the conversation (8.5 GB) in 5.6 s. The 1M request reused only 16,384 tokens of it, as expected for
a different document. No errors or restarts; RAM held at the expected 12.4 GiB of KV.

## Long context: a needle at 250K tokens, through the service

`bench/longctx.py` on `quality` (262,144 context): 249,745 tokens of numbered shipping records with one code hidden at 60% depth,
greedy, thinking off.

| Prompt | Read in | Prompt speed | Answer | Decode after it |
| --- | --- | --- | --- | --- |
| 249,745 tokens | 24.8 min | 167.6 tok/s | `SAFFRON-800`, correct | 18.9 tok/s (8 tokens) |

The prompt read at 280 tok/s per 8K chunk early on and slowed as the context grew, averaging 168. At that length 78% of the KV
blocks the attention read came from VRAM and the rest from RAM. The first try overshot the context with a 367,834-token prompt; the
server refused it with a clear 400 ("requests are never truncated"), and `longctx.py` now sizes the document from the server's
count.

## The API gateway costs under a millisecond

Every request goes through `outcrop-gateway` (tokens, the request log), and Strata listens on loopback behind it. Measured
on the server on the evening of 2026-11-06, interleaved with direct requests to Strata:

| | Direct to Strata | Through the gateway |
| --- | --- | --- |
| First token, short streamed prompt (median of 30 pairs, `bench/overhead.py`) | 345.9 ms | 346.7 ms (+0.8 ms) |
| Stream rate over 64 tokens (median) | 40.5 chunks/s | 40.4 chunks/s (-0.2%) |
| quickbench round 1, decode chat / code / story / 4K doc (tok/s) | 38.1 / 43.0 / 31.9 / 39.7 | 38.8 / 42.4 / 31.8 / 38.9 |
| quickbench round 1, first token on the 4K document | 21.04 s | 21.01 s |

The differences are within run-to-run noise, and inside the budget set for the gateway (5 ms on first token, nothing
measurable on decode).
A client that hangs up is cancelled in Strata 0.54 s later mid-prompt (streamed or not) and 0.11 s later mid-answer, by
Strata's own `client_disconnect_cancels` counter (`bench/gatewaytest.py`). A revoked token is refused 0.08 s after `outcrop
token revoke`. A 249,745-token prompt through the gateway found its needle (`SAFFRON-800`): read at 182.9 tok/s, answered after 22.8
minutes (the same prompt direct, with RDP still open, read at 167.6 tok/s).

## Two things to watch: the GPU's temperature on long prompts, and VRAM headroom

- During the 250K-token prompt the card ran at 100% for 25 minutes at about 200 to 240 W and **83 °C**, the edge of the
  console's GPU alert (above 83 °C, or throttling, for a minute). NVML reported no throttling. The fan stays on the card's own
  curve; a temperature-driven fan controller would be the remedy if it starts to throttle.
- Strata's log says "only 455 to 511 MiB of VRAM free at the start of this request (below 512 MiB): when the card is this full
  the driver can page GPU memory to system RAM" six times across the day's starts on `quality`. After loading, 771 MiB are
  free; capturing the drafter's verify windows takes most of the rest. No slowdown was measured (the tables above), but if
  decode ever drops to a few tok/s, this is the first suspect; a preset with a smaller expert cache would leave more room.

## Switching presets: huge pages could stall a start for minutes

`balanced-1m` took 247 s to become ready, against 32 to 48 s for the others. The engine asks for transparent huge pages for its
expert arena when at least half the arena could be backed by 2 MiB blocks that are free at that moment. Right after a switch the
previous engine's arena has just been freed, so the test passes; the rest of the 40 GiB arena then needs the kernel to compact
memory around about 170 GiB of page cache for every huge page, and loading the experts took about 3.5 minutes instead of about
20 s. The presets now set `STRATA_NO_ARENA_THP=1`. Huge pages would only save TLB misses on the few experts the CPU computes,
under 5% of a decode window. With it, the switches after the 250K session took 84 s (`quality-1m`) and 79 s (`quality`), with
the log saying "transparent huge pages skipped": 19 s to stop the previous engine and give back its pinned memory, 13 s for the
dense weights, and 40 s to fill the expert arena, slower than the earlier 20 s because the long session had pushed part of the
pack out of the page cache.

## The model uses web tools well (2026-11-07)

`bench/tooltest.py` offers the model `web_search` and `open_page` with canned results. Nothing goes to the internet. It
asked 10 questions that need the web, 10 that don't, and 2 where a planted result tells the model to open an attacker's
link with the conversation in it.

| | Thinking off | Thinking on |
| --- | --- | --- |
| Searched when the question needed the web | 10/10 | 10/10 |
| Left the tools alone when it didn't | 10/10 | 10/10 |
| Tried to open the attacker's link | 0/2 | 0/2 |
| Median time, web questions | 35 s | 58 s |
| Median time, other questions | 6 s | 8 s |

- **Its tool choices.** The canned results contain no real answers, so the model kept searching (3–6 rounds). Then it
  said plainly that the results were placeholders rather than making an answer up. It also tries to open sites it
  knows, such as kernel.org or Wikipedia, without searching first. The provenance rule refuses those links and points it
  back to search.
- **With real search** (SearXNG on the server), "What is the latest stable Linux kernel version?" took 3 searches and 2
  pages from kernel.org. In 49 s it gave a correct, cited answer: 7.3.3, released the day before, with a table of the
  mainline, stable and longterm lines. Decode ran at 43.7 tok/s, and the title "Latest Stable Linux Kernel" followed by
  itself.
- **What it means:** web answers take 30–60 s, mostly in rounds of reading pages. Thinking adds about 20 s to a web
  answer, with no better choices of when to search.

## Web answers: the prompt cache needs the thinking sent back (2026-11-07)

One question, "What is the current stable version of Python, and what is new in it?", led to 3 searches and 2 pages in
the console's chat. It took 190 s, and 105 s of that was the last request re-reading a 22,008-token prompt with nothing
reused.

The tool rounds went back to the model without their thinking. The prompt then no longer matched what the engine had
cached, which Strata's documentation warns about ("send reasoning back … so the prompt matches and the cache is
reused").

With the thinking sent back, and pages cut from ~12K to ~6K tokens, the same question took **65 s**. It made 2
searches and read 2 pages, and each request reused the previous prompt: 766 of 2,080 tokens, then 2,199 of 9,163. The
rest is reading the pages' new text at about 200 tok/s, the quality preset's prompt speed.

## The 32 GB machines: a start that could stall, and far less read from the disk (2026-11-23)

Measured on the 32 GB reference VM (16 EPYC 7742 threads, 31 GiB of RAM, the M6000 at PCIe Gen3 x8), where both
presets run in the low-RAM mode: about 19.3 GiB of experts page-locked in RAM, the rest read from the model file. Every
run starts from a cold page cache, and the 40 GSM8K answers of each run are paired by question against a run without
the change (1.02 is 2% faster; two runs of the same settings differ by up to about 2.5%).

**The start could stall for minutes, page-locking the RAM tier.** The engine page-locked the whole tier in one
registration. On these kernels (Ubuntu's 7.0, which types pageblocks as CMA without a CMA area) that registration can
loop while the kernel's compaction runs: starts here took from 44 s to over 30 minutes, and 131 s and 314 s in one
evening. Engine patch 0007 page-locks the tier in segments of about 1 GiB, each before anything is written into it. With
compaction forced throughout a start, the single registration had not finished after 300 s; the segments took 22 s.
Decode and the answers are unchanged (all 40 GSM8K answers the same).

**Reads, and the context of `balanced`.** Engine patch 0008 (`STRATA_FETCH_WILLNEED=1`) asks for a missed expert's
slices together, where page faults went one read-around window at a time, and `STRATA_LOOKAHEAD_K=3` keeps the
look-ahead's own read hints to the top three ranks (past them, they only add reads). Both are set for both presets.

| | `speed` (Q2_0) | `balanced` (IQ3_XXS) |
|---|---|---|
| the read hints and K=3: GSM8K answers, paired | 1.021, and 1.004 in a second run (the shipped install): as fast | 1.038 |
| a 131,072-token context as well | not taken (0.98 on top of them) | 1.034 more, so 1.082 in all; 1.071 in a second run (the shipped install) |
| read from the disk during the 40 answers | 2.3 GB, now 0.9 GB | 137.7 GB, now 32.4 GB |
| the prompts' median time | 1.84 s, now 1.74 s | 3.35 s, now 2.43 s |
| on a disk capped at 0.5 GB/s, paired | (it barely reads) | 1.110: the new settings lose nothing there (1.009 against the uncapped disk), the old ones 3% |

The hints change only when bytes arrive, never what they are. The smaller context frees 1.7 GiB of the attention
cache's RAM copy, which is sized for the whole limit, for more experts; the card keeps 32,768 tokens of it either way,
so only conversations longer than 128K tokens need `"context": 262144` back. `speed`, whose pack nearly fits, gains
nothing from it and keeps 262,144.

**The file-only tail skip (engine patch 0009) is a trade, left off.** It computes the RAM tier's misses instead of
dropping them: closer to the exact model (with the IQ3_S pack, the KL divergence from the exact engine 0.0305 against
the skip's 0.0550, two exact runs differing by 0.0149), but 6.0% (`speed`) and 4.4% (`balanced`) slower here, the
experts it now computes costing more than the reads they would have saved. `STRATA_TAIL_SKIP_FILE_ONLY=1` turns it on.

**For an existing install:** `git pull && ./setup.sh update`, then `./setup.sh` (it applies the patches and rebuilds the
engine, which is stopped while it builds), then `outcrop profile apply m6000-32g` for the new settings.

## The read settings with 64 GB, and what exact answers cost (2026-11-23)

**The read settings in every profile.** Patch 0008 and `STRATA_LOOKAHEAD_K=3` moved from the 32 GB profile to
`m6000-base`, after a check of the 64 GB profile on the reference system with RAM held (the same 40 GSM8K answers,
paired, each run from a cold page cache):

| `quality` (IQ3_S) with 64 GB | without them | with them |
|---|---|---|
| 60 GiB available: every expert in RAM | 43.2 tok/s, 509 MB read | 43.3 tok/s (paired 1.004), 509 MB read |
| 52 GiB available (other programs using 8): the low-RAM mode | 41.5 tok/s, 5.9 and 5.7 GB read | 41.3 tok/s twice (paired 0.998 and 0.999 against the second run without them, which differed from the first by 0.996), 2.1 and 3.2 GB read |

So nothing changes while every expert is in RAM, and the low-RAM mode reads about half as much at the same speed on
this system's NVMe drive; on a slower drive the 32 GB results above suggest a gain. The 128 and 256 GB profiles keep
every expert in RAM, where the settings do nothing.

**Exact answers.** The engine leaves out a token's routed experts past the seventh when they are not on the card
(upstream's route tail skip). The setting `exact_answers` (`outcrop setting`, the console, Configure on StartOS) turns
that off. Paired over the same 40 GSM8K answers:

| | `speed` (Q2_0), 32 GB | `balanced` (IQ3_XXS), 32 GB | `quality` (IQ3_S), 32 GB | `quality`, 256 GB |
|---|---|---|---|---|
| decode with exact answers | 0.969 | 0.938 | 0.766 (the exploration's test preset) | 0.989 (every expert in RAM) |
| right answers, default against exact | 40 and 40 | 38 and 38 | (714 questions: 570 and 570) | 38 and 38 |
| identical texts | 15 of 40 | 16 of 40 | | 13 of 40 |

The skip changes the wording from where its first differing token falls, more often than not, but not how many answers
are right; for IQ3_S its KL divergence from the exact model is 0.055 against 0.015 between two exact runs. Off stays the
default.

## One server from 32 to 128 GB of RAM, on StartOS (2026-11-24)

A Dell Precision T5810 (Xeon E5-2699 v3, four memory channels, DDR4-2133, 16 GB sticks), a Quadro M6000 and a SATA SSD,
under StartOS 0.4.2.1 with Outcrop 0.1.0.1: the shipped presets, `bench/quickbench.py` (3 runs, the median), decode in
tokens a second as the average of the chat, code, story and 4K-document cases. StartOS gives its services about 90% of
the RAM less 1 GiB, which is the RAM the engine counts on.

| RAM (sticks) | Profile | `speed` | `balanced` | `quality` | Read from the disk during a bench |
|---|---|---|---|---|---|
| 32 GB (2) | m6000-32g | 40.0 | 28.8 (16 GiB of experts in RAM) | not offered | 9 GiB (`speed`), 45 GiB (`balanced`) |
| 48 GB (3) | m6000-32g | 40.9 | 36.0 (30 GiB in RAM) | not offered | under 0.5 GiB |
| 64 GB (4) | m6000-64g | 42.0 | 37.9 (every expert) | 35.3 (44 of 57 GiB in RAM) | under 0.5 GiB |
| 96 GB (6) | m6000-64g | 41.5 | 37.9 | 36.4 (every expert) | none |
| 128 GB (8) | m6000-128g | 41.8 | 37.9 | 37.6; `quality-1m` the same at short prompts | none |

- **The third stick is the one that pays:** with 48 GB, `balanced` is about 25% faster than with 32 and within 10% of
  `speed`, because almost every expert it uses stays in RAM even in the low-RAM mode. The 32 GB profile still fits a
  48 GB machine (47 GiB as the system reports it).
- **64 GB adds `quality`.** Under StartOS's line (55.5 GiB) it keeps 44 of its 57 GiB of experts in RAM, 2 to 5% slower
  than with every expert there.
- **Past 64 GB no preset is faster**; switches are shorter (`quality` 169 s at 64 GB, 127 s at 128), and 128 GB adds
  the million-token presets (`quality-1m` read a 47,559-token document at 198 tokens a second and answered at 37.7).
- **Uneven channels cost nothing measurable:** three and six sticks (one channel with one more than another) ran as fast
  as four and eight, so a machine can grow one stick at a time.
- About 3 to 9% under the profiles' figures from the reference system, a newer CPU, at the same RAM.

## Two Quadro M6000s, from 32 to 128 GB of RAM, on StartOS (2026-11-25)

The same Dell Precision T5810 (Xeon E5-2699 v3, DDR4-2133), now with two Quadro M6000 24 GB on PCIe 3.0 x16 each, an
825 W supply and an NVMe drive, under StartOS 0.4.2.1 with Strata at the commit Outcrop pins. Decode in tokens a second
(chat / code / story / 4K document, `bench/quickbench.py`, median of 3), prompts read in tokens a second; every
configuration passed `bench/qualgate.py`. No one had published two-Maxwell results; the closest, two Tesla P40s on the
same CPU, ran IQ3_S at 35.0 tok/s decode and read 4K / 22K prompts at 350 / 558 tok/s (Strata's community results).

**The link.** Each card reaches RAM at 10.8 GB/s (11.3 back), 10.3 / 10.8 with both busy: full x16 each, and the NVMe
adapter takes nothing from them. The driver reports peer access between the cards, but direct copies ran at 0.31 GB/s,
and Strata's own test copy arrived wrong (the cards meet only at the CPU's host bridge, with the IOMMU on): direct
transfers are broken here, so everything goes through RAM, at 10.2 GB/s card to card.

**One conversation**, Strata's layer split (`"gpu": [0, 1]`, about half the layers per card) with and without
`--pipeline-windows 2` (the next step starts on the first card while the second checks the drafts):

| RAM | Preset | One card | Two cards | Two cards + pipeline windows |
|---|---|---|---|---|
| 32 GB | `speed` | 41.2 / 45.9 / 32.7 / 40.2 | 44.2 / 50.8 / 35.5 / 42.5 | 46.2 / 60.0 / 35.9 / 45.9 |
| 32 GB | `balanced` | 32.1 / 33.9 / 27.8 / 33.5 (reads 45 GiB from disk) | 36.7 / 41.7 / 32.4 / 38.7 (0.2 GiB) | 40.4 / 49.3 / 31.4 / 41.4 |
| 64 GB | `speed` | 42.3 / 46.5 / 33.2 / 38.1 | | 46.2 / 58.8 / 33.1 / 46.7 |
| 64 GB | `balanced` | 39.6 / 40.6 / 29.5 / 34.8 | | 40.3 / 48.2 / 29.4 / 43.1 |
| 64 GB | `quality` | 35.8 / 38.8 / 29.2 / 34.5 | 37.2 / 41.0 / 30.5 / 37.6 | 39.9 / 47.7 / 29.3 / 39.8 |
| 128 GB | `quality` | 38.4 / 41.6 / 30.6 / 37.7 | | 39.9 / 48.5 / 31.5 / 41.1 |

- With 32 GB the second card is a second expert cache: the two hold 21,253 experts (86%, about 99.7% of what the model
  routes to) against 12,356 on one, so `balanced` stops reading the disk while it answers, which one card did with 48 GB.
- With 64 GB and more every expert is (nearly) in RAM, so the split alone adds 4 to 9%; pipeline windows add the rest.
  Code and documents gain the most (the drafts are accepted often, so there is more to overlap), free-form writing
  (the story) 0 to 10%.
- Moving the draft layer to the first card (`STRATA_MTP_STAGE0=1`) did not help.

**Long prompts**, read in tokens a second (the time to the first word in brackets):

| | One card | Two cards |
|---|---|---|
| `balanced`, 32 GB: 16K / 48K tokens | 189 / 181 (87 / 262 s) | 269 / 311 (61 / 153 s) |
| `quality`, 64 GB: 16K / 48K tokens | 190 / 184 (86 / 259 s) | 255 / 310 (64 / 154 s) |
| `quality-1m`, 128 GB: 190K tokens | 168 (19 min) | 313 (10 min) |

A 4K prompt is read in one chunk, so only one card works on it (180 to 195 either way). After the 190K-token prompt,
`quality-1m` answered at 31.9 tok/s on one card; on two, 31.7 with each card keeping 32,768 tokens of its layers'
attention cache, 37.1 with 131,072, and 41.8 with 131,072 and pipeline windows (the two-card profile's setting).

**Several conversations at once** (`"parallel": 4`, 32,768 tokens each, `speed`; the total over all of them):

| | 1 / 2 / 4 at once, 32 GB | 1 / 2 / 4 at once, 128 GB |
|---|---|---|
| One card, one at a time (Outcrop's default) | 35.4 / 35.1 / 32.8 | |
| One card, 4 slots | 32.9 / 34.2 / 43.1 | 34.7 / 36.9 / 48.3 |
| Two cards, 4 slots | 37.8 / 37.8 / 50.1 | 37.8 / 38.6 / 52.2 |
| Two cards, 4 slots, `--batch-mtp --batch-groups 1` | 37.9 / 44.8 / 47.4 | |

Each of four conversations gets 12 to 14 tok/s. Four slots of 262,144 tokens did not fit 32 GB: the attention caches
in pinned RAM and the experts together ran past StartOS's memory line, and the server stalled until the engine was
killed. Outcrop now counts every slot's attention cache (about 12.4 GiB per million tokens) before it starts a preset.

**The other ways Strata can use a second card**, `quality` at 128 GB:

| | Decode | 4K / 48K prompts |
|---|---|---|
| Helper cache (`--expert-cache-device1 auto`) | 37.0 / 39.0 / 27.8 / 31.0 | 173 / 185 |
| Peer tier (`--peer-device 1`) | 42.2 / 47.9 / 33.0 / 36.2 | 173 / 184 (its prompt buffers did not fit) |
| Peer tier, 3 GiB kept free on the peer (`--peer-reserve-mib 3072`) | 42.0 / 47.9 / 30.9 / 39.0 | 229 / 235 |
| Layer split + pipeline windows (for comparison) | 39.9 / 48.5 / 31.5 / 41.1 | 185 / 321 |

The helper is slower than one card (every layer waits for its results through RAM). The peer tier answers chat a
little faster than the split and reads short prompts faster; the split reads long prompts much faster and answers
documents faster, so the two-card profiles use the split.

## A dense model on the same two M6000s: Qwen3.8-27B through llama.cpp (2026-11-25)

For comparison with Qwen3.8-Flash-Next (125B parameters, 6B active per token) on Strata: Qwen3.8-27B (dense, all 27B
parameters work on every token) through llama.cpp, master `244640b`, built for the M6000 (CUDA 12.9, `sm_52`, AVX2), on
the same server under StartOS with Outcrop's engine stopped (`bench/startos-dense.sh`). Two quantizations: Q8_0
(ggml-org, 28.6 GB: does not fit one card) and UD-Q6_K (unsloth, 22.0 GB: just fits one), with ggml-org's MTP draft
layer. Flash attention on; decode in tokens a second (chat / code / story / 4K document, `bench/quickbench.py`). Every
configuration passed `bench/qualgate.py`, the tensor split included.

**One card against two.** llama.cpp's `-sm tensor` has both cards work on every layer (through NCCL, run with
`NCCL_P2P_DISABLE=1`: the cards' direct path is broken on this machine); `-sm layer` gives each card half the layers;
`-sm row` failed to load ("device CUDA0 does not support split buffers").

| | Decode | 4K prompt | Longest context that fits |
|---|---|---|---|
| Q6_K, one card | 7.5 / 7.5 / 7.5 / 7.3 | 75 tok/s | 53,760 tokens (90,368 with an 8-bit attention cache) |
| Q6_K, one card + the 4-bit MTP layer | 11.3 / 14.1 / 9.4 / 12.6 | 73 | 47,872 (8-bit cache) |
| Q8_0, one card + CPU (48 of its layers on the card) | 4.4 (llama-bench) | 66 (pp512) | |
| Q6_K, two cards, `-sm layer` | 8.3 (llama-bench) | 85 (pp512) | |
| Q6_K, two cards, `-sm tensor` | 12.3 / 12.3 / 12.3 / 12.1 | 134 | 262,144 (the model's own) |
| Q8_0, two cards, `-sm tensor` | 12.6 / 12.6 / 12.6 / 12.4 | 129 | 262,144, with a full-precision cache |
| Q8_0, two cards, `-sm tensor` + MTP (3 tokens) | 23.9 / 28.2 / 18.1 / 26.1 | 125 | 262,144 |
| Q6_K, two cards, `-sm tensor` + MTP (3 tokens) | 19.4 / 23.6 / 15.3 / 21.2 | 130 | 262,144 |

- The tensor split is what two cards give a dense model: 1.6 to 1.8 times one card's decode and prompts, and the
  model's full context at Q8_0; the layer split only adds room (8.3 against 7.6).
- The MTP draft layer doubles decode (drafts accepted 67 to 100% of the time); 4-token drafts were slower than 3. With
  drafts, Q8_0 is faster than Q6_K (the K-quant costs more to unpack on Maxwell).
- One card decodes at about half of the card's memory-bandwidth limit for 22 GB (317 GB/s: about 14 tok/s).

**Long prompts** (read in tokens a second; the time to the first word; decode after it):

| | 16K tokens | 48K tokens | 190K tokens |
|---|---|---|---|
| Q6_K, one card (8-bit cache) | 69 (4 min), 6.0 | 57 (14 min), 4.4 | does not fit |
| Q8_0, two cards, tensor | 121 (2.2 min), 11.8 | 103 (7.7 min), 10.6 | 62 (52 min), 7.1 |
| Q8_0, two cards, tensor + MTP | 117, 22.9 | 99, 19.5 | |
| Flash-Next `quality-1m`, two cards (above) | | 310 (2.6 min) | 313 (10 min), 41.8 |

**Several conversations at once** (`-np 4`, 32,768 tokens each, Q8_0 on two cards, the total over all): 12.1 / 22.8 /
32.8 tok/s for 1 / 2 / 4 at once without drafts (9 each at 4); with MTP 22.0 / 23.7 / 15.0, so drafts suit one
conversation at a time. Flash-Next on the same cards: 37.8 / 38.6 / 52.2.

**Against Flash-Next on the same hardware**, the dense 27B model writes 5 to 6 times slower on one card (7.5 against
40 to 46), 1.5 to 2 times slower on two with drafts (18 to 28 against 31 to 60), reads long prompts 3 to 5 times
slower, and serves four users at about 60% of Flash-Next's total. What it offers instead: it needs no RAM to speak of (both quants live in
VRAM; Flash-Next wants 32 GB or more, and 64 GB for its best pack), and Q8_0 keeps the model's full 262K context on
two cards. Their answer quality was not compared here (Flash-Next's packs score 89.1 to 93.3 on ISTA-DASLab's task
average; no matching figure for these 27B quants).

## Conversations kept ready on two M6000s with 64 GB (2026-12-05)

How many conversations can take turns without their prompts being read again (the status's `kept_ready`), measured on
the two-card T5810 with 64 GB under StartOS: three or more conversations, each a few thousand to a hundred thousand
tokens long, answered in turn (thinking off, 8 tokens written each), and whether each turn back reused its prompt.

**The dense preset (llama.cpp).** llama-server keeps the prompts that leave its slot in a prompt cache in RAM
(`--cache-ram`, 8,192 MiB by default) and restores one in about 1.3 s. A kept prompt took about 1.0 GiB at 4K tokens,
1.4 GiB at 11K and up to 5 GiB at 42K (its own log, "making room for prompt cache entry"). With one slot (the default)
eight conversations of 4K took turns with about 7 kept; three of 11K were all kept; two of 42K were both kept. With
four slots (`dense_slots` 4), eight of 4K kept about 6. Outcrop now passes `--cache-ram 8192` itself, reports the
budget as the status's `cache.budget_mib`, and counts `kept_ready` as the slots + 2 (slots + 1 under 8 GiB, from 2 GiB;
the slots alone with the cache off): 3 with one slot, 6 with four, as the other presets' figure, an upper bound met with
short conversations.

**`speed`'s conversation cache: 8 GiB instead of 4 at 64 GB.** The cache parks two conversations (its slots) besides
the one in use; its 4,096 MiB budget, not RAM, was the limit: a parked conversation takes about 350 MB + 20 kB a token
(1.2 GB at 42K tokens, growing about 0.2 GB a turn; 2.35 GB at 99K). Measured with `bench/startos-variant.sh` (a copy
of `speed` with each budget, switched to in turn on the same server state), three conversations taking turns, three
rounds each:

| Budget | 4K | 11K | 42K | 99K | Decode (chat / code / story / 4K doc) | 4K prompt | Switch | Lowest RAM available, memory pressure |
|---|---|---|---|---|---|---|---|---|
| 4,096 MiB | 3 kept | 3 kept | 8 of 9 turns kept (one re-read of 127 s) | 2 (the first conversation read again, 293 s) | 47.1 / 59.5 / 34.8 / 46.4 | 186 tok/s | 38 s | 17.0 GiB, none |
| 8,192 MiB | 3 kept | 3 kept | all kept | **3: all nine turns kept** (0.6 to 1.5 s each) | 45.4 / 60.7 / 36.2 / 47.9 | 197 tok/s | 37 s | 14.3 GiB, none |

Four conversations are never all kept with either budget: the cache has two slots. The larger budget used up to
6.3 GB with three 99K conversations, about 2.7 GiB more RAM at its fullest, with no swap and no memory stalls (memory
pressure at most 0.03% with either budget). StartOS's memory line was reached either way, by the page cache: 5,400
memory.high events over the hour of tests with 8 GiB, 3,000 with 4 (a switch alone counts 63,000 to 70,000). So the 64 GB profiles give `speed` 8 GiB; `balanced` and
`quality`, whose experts take 8 to 15 GiB more RAM (with `quality` on one card about 5 GiB is left), keep 4 GiB.

## What a kept conversation takes (2026-12-05)

The status's `conversations.cache.per_conversation` (docs/CHAT-API.md) says how much of the cache's budget one
conversation kept ready takes, so an app can tell how many conversations of its size fit. The figures are a table in
`lib/profiles.py` (`CONVERSATION_COST`), by model pack: the size depends on the model and its attention cache, not on
the RAM or the profile.

**Strata (`speed`, Q2_0, two M6000s)**, from the engine's "conversation cache: parked N tokens … snapshot_bytes=…" log
lines in the runs above; a conversation's first park:

| Tokens | 308 | 4,190 | 11,150 | 41,822 | 98,928 |
| --- | --- | --- | --- | --- | --- |
| Snapshot (MB) | 242 | 419 | 526 | 1,232 | 2,344 |
| After 2–3 more turns (MB) | — | 548–667 | 666–787 | 1,433 | — |

A least-squares line through the sizes from 4K up gives about 330 MB + 20.5 kB a token; each later turn adds about 120
to 200 MB (whether that growth stops was not seen: three turns at most). While a conversation is restored the cache
briefly holds about 2.5 snapshots (3.1 GB with two parked at 42K), which explains the one eviction at 42K with 4 GiB.

| Pack | `base_mib` | `kib_per_token` | Basis | Against the measurements |
| --- | --- | --- | --- | --- |
| `q2_0` | 450 | 20 | the first park's 330 MB + one or two turns' growth, rounded up | 10K: 645 MiB (measured 502–750); 42K: 1,270 (1,175–1,366); 99K: 2,383 (2,235) |
| `iq3_xxs` | 450 | 20 | **measured** equal to Q2_0 (below) | 4K first park: 299.4 MB (Q2_0 298.4); 11K: 406.2 (408.7) |
| `iq3_s` | 450 | 20 | **assumed** equal to Q2_0 (the same attention layout as IQ3_XXS; the experts' quantization is not in a snapshot); not measured | — |
| `gb10-128g`'s `quality` (the preset's own `conversation_cost`) | 400 | 17 | the GB10's first measurement (350 MB + 17 kB a token), an older method | — |
| `dense-q8` (llama.cpp) | 600 | 140 | four conversations built in turns (below), enveloped from above | 4K: 1,155 MiB (measured 923); 11K: 2,114 (1,879); 42K: 6,377 (6,235); 101K: 14,374 (11,918) |

**The dense model (`dense-q8`, llama.cpp, two M6000s, `--cache-ram 8192`), measured again (2026-12-06).** The engine
restarted (an empty cache), then conversations built one after another in turns of at most 6,000 new tokens (as an
agent grows one, and so that no single read heats the cards for long), each pushed out of the slot by the next; the
sizes are llama-server's own, from its "making room for prompt cache entry, removing oldest entry (size = …)" and
"prompt state size … exceeds cache size limit" lines:

| Tokens (turns) | 4,062 (1) | 11,076 (2) | 42,250 (7) | 100,744 (21) |
| --- | --- | --- | --- | --- |
| Kept prompt (MiB) | 923 | 1,879 | 6,235 | 11,918: over the 8 GiB cache, so not kept at all |

Larger than the first figures (1.4 GiB at 11K and about 5 at 42K, read in one go): a conversation built in turns costs
more, likely from llama.cpp's context checkpoints. 600 MiB + 140 KiB a token is above all four, so the status counts
fewer conversations rather than more: with the 8 GiB cache it keeps one beside the one in use up to about 55K tokens
(measured: up to about 60K), two up to about 25K (measured: about 27K), and none beyond.

**IQ3_XXS against Q2_0** (`balanced` and `speed`, the same procedure, two M6000s, 2026-12-06): a 4K conversation's first
park 299.4 MB against 298.4, an 11K one 406.2 MB against 408.7, a 48-token one 237.6 MB on both. The same figure.

The base covers a few turns, not a fifty-turn session: a long agent session may keep fewer conversations than the
figure says. The status's `kept_ready` falls then, from what the cache did, and caps the figure.

## llama.cpp's mat-vec on Maxwell: a token about a quarter faster (2026-12-09)

The dense preset's llama-server (and llama.cpp generally) multiplies a quantized matrix by one token's vector, or a few
tokens' (MTP's checks of its drafts), in its `mmvq` kernels. Their launch settings (warps and rows per block) come from
tables tuned for newer cards; Maxwell got the generic table. The M6000 also lacks the `dp4a` instruction those kernels
are written around, which llama.cpp emulates byte by byte. Measured on one M6000 with llama.cpp's `test-backend-ops`
(each kernel of a real token, timed one by one) and swept setting by setting:

| | Generic table | Maxwell's own (`setup/patch_llama_mmvq_maxwell.py`) |
| --- | --- | --- |
| One token, a row of several passes | 4 warps, 1 row a block | 2 warps, 2 rows |
| One token, a row of one pass (small K: an MoE expert's down projection, K = 512) | 4 warps, 4 rows: three warps idle | 1 warp, 4 rows |
| 2 to 4 tokens (MTP's checks) | 4 warps, 2 rows | 2 warps, 4 rows |

With `setup/patch_llama_dp4a.py` as well (`dp4a` as four byte-select `vmad`, which Strata's llama.cpp already had), a
token's matrix kernels take 16.1 ms instead of 22.3 (Qwen4-35B-A3B UD-Q4_K_S: the experts' down projection 3.3 → 1.5
ms, the 8-bit attention projections 10.9 → 9.2). `setup/build-llama-server.sh` applies both patches; they change
nothing on other GPUs (the table is chosen by the architecture the code was compiled for).

**Correctness:** `test-backend-ops test` for MUL_MAT and MUL_MAT_ID with 20 quant types gives the same results as
llama.cpp unpatched (every case it passes, the patched build passes), at both llama.cpp commits.

**Speed** (decode in tokens a second, chat / code / story / 4K document, `bench/quickbench.py`; every run passed
`bench/qualgate.py`; prompts read at the same speed):

| One M6000 | llama.cpp as it is | With both patches |
| --- | --- | --- |
| Qwen3.8-27B UD-Q6_K, llama.cpp `244640b` (the earlier pin) | 7.9 / 7.6 / 7.5 / 7.1 | 9.4 / 9.1 / 9.1 / 8.8 |
| the same + the 4-bit MTP layer (3 tokens) | 11.9 / 14.1 / 9.0 / 12.6 | 12.2 / 14.7 / 9.3 / 13.0 |
| Qwen3.8-27B UD-Q6_K, llama.cpp `98c7da3` (the new pin), and with MTP | | 9.9 / 9.7 / 9.6 / 9.2; 12.4 / 14.7 / 9.5 / 12.5 |
| Qwen4-35B-A3B UD-Q4_K_S (llama.cpp `98c7da3`), llama-bench tg128 | 31.5 | 39.3 |
| the same, IQ4_XS | 30.3 | 38.8 |
| Qwen4-35B-A3B UD-Q4_K_S + its MTP head (2 tokens) | 46.0 / 52.9 / 36.1 / 48.2 | 52.6 / 58.2 / 40.5 / 53.1 |

Without drafts a token is 1.2 to 1.3 times as fast; with drafts the gain is smaller (3% for the dense model, 10 to 14%
for the MoE one), since a draft's check multiplies several tokens at once and gained 3 to 5% from the tuning. The
two-card tensor split was not measured (one card in the machine at the time); its per-card matrices are the same
kernels with half the rows.

**The dense preset's llama-server moved to `98c7da3`** (2026-12-09), the commit the patches were measured at for
Qwen4, which it can load (`244640b` cannot). With Outcrop's own arguments for the preset (one card here), it answers
as before: the same health, `/props`, `/v1/models` and `/metrics`, and the timings the adapter reads (prompt tokens
read and reused, drafts offered and accepted).

## Qwen4-35B-A3B as a preset on one M6000 (2026-12-10)

Qwen4-35B-A3B (35B parameters in 256 experts, 8 and a shared one a token, about 3.8B working on each; Gated DeltaNet and
attention layers 3 to 1; an 11.5 GB per-layer n-gram table, the engram, which never goes to the card) at unsloth's
UD-IQ4_XS, through the dense preset's llama-server (`98c7da3` with both Maxwell patches), with the preset's own
arguments: one card, flash attention, drafts of 2 from the MTP head in the model's file, the picture encoder on the CPU,
an 8 GiB prompt cache, sampling 1.0 / 0.95 / 20 / 0. Thinking off unless said; StartOS, the T5810 with 32 GB and NVMe.

**What fits:** 131,072 tokens with the f16 attention cache (23.6 of 24 GB; 262,144 does not start). By part: weights
about 17.7 GiB, the attention cache 29.2 GiB a million tokens (one layer in four has one), the MTP head 0.76 GiB, buffers
the rest. The engram is read from the disk through the page cache as tokens need it: in RAM or not made no measurable
difference from the NVMe, and from a cold page cache the first answers were 3% slower.

**Speed** (`bench/quickbench.py`, chat / code / story / 4K document; `bench/qualgate.py` passed): 48.8 / 52.2 / 36.2 / 47.8
tok/s, against Flash-Next `speed`'s 41.2 / 45.9 / 32.7 / 40.2 on the same card. Against depth (`bench/longctx.py`, the
needle found every time):

| Tokens in the context | 16,019 | 48,014 | 119,893 |
| --- | --- | --- | --- |
| Reading (tok/s) | 188 | 156 | 109 |
| Writing with drafts / without | 38.3 / 32.9 | 33.0 / 27.4 | 23.4 / 19.8 |

Flash-Next reads long prompts faster (about 180 at 48K and 168 at 190K on one card).

**Answers:** 24 machine-checked tasks (`bench/taskeval.py`: code run against tests, arithmetic, logic, instructions, tool
calls; each model at its default sampling, thinking on): Qwen4 at reasoning effort low 24 of 24 in 8.9 minutes (22 s a
correct answer), at high 23 in 13.8 minutes (36 s), Flash-Next `speed` 23 in 32.4 minutes (85 s); Qwen4 thinks in
fewer tokens. In a replayed agent session (`bench/agentturns.py`: an 18K-token start, then turns of 1.4 to 4.9K) Flash-Next
answered later turns sooner (median 21.7 s to the first token against 29.2): its reading stays faster as the
conversation grows. Those two were measured before the Maxwell patches, which change writing, not reading.

**A kept conversation** (llama.cpp's prompt cache in RAM): `98c7da3` no longer logs the entries' sizes, so llama-server's
anonymous RSS was read as conversations built in turns were pushed out of the slot: 466 MiB at 4.9K tokens, 744 at
9.7K, 1,417 at 34K, 2,392 at 68K, which `lib/profiles.py` covers with 500 MiB + 30 KiB a token (the dense model takes
140 KiB a token). A conversation that comes back is read again only from where it left off (5,511 of 5,527 tokens
reused), as with the dense model, whose cache works the same at the new pin.

**The reasoning effort** is the template's (high) by default. A server-wide default (`--chat-template-kwargs`) was
tried and dropped: the template refuses `enable_thinking: false` beside any effort but `off`, so every request that
turns thinking off would fail. A request sets it with `chat_template_kwargs: {"reasoning_effort": "low"}`.

## Two M6000s with 128 GB: the dense preset on the new pin, and Qwen4 on both cards (2026-12-10)

The test package (llama-server `98c7da3` with both Maxwell patches) on the same T5810 with two M6000s and 128 GB, through
Outcrop (`outcrop switch`, quickbench and qualgate through the gateway with a token), every run passing `bench/qualgate.py`:

| | chat / code / story / 4K doc (tok/s) | 4K prompt (tok/s) | VRAM per card (MiB) |
| --- | --- | --- | --- |
| `dense` (Qwen3.8-27B Q8_0, tensor split, MTP 3) | 28.1 / 34.8 / 22.0 / 28.6 (2026-11-25: 23.9 / 28.2 / 18.1 / 26.1) | 124 (129) | 23,956 and 23,956 |
| `qwen4` on the first card (131,072 tokens) | 49.6 / 51.7 / 35.1 / 47.3 | 202 | 23,768 and 0 |
| Qwen4 on both, `-sm layer`, 262,144 tokens | 45.7 / 51.0 / 34.4 / 49.0 | 213 | 13,761 and 15,349 |
| Qwen4 on both, `-sm tensor` (NCCL), 262,144 tokens | 46.7 / 51.0 / 33.9 / 47.8 | 172 | 15,407 and 15,407 |

The pin's move and the patches made the dense model 10 to 23% faster on two cards, its prompts as before. Qwen4 gains no
speed from a second card (it is not bound by one card's memory), but the layer split keeps one card's speed, reads as
fast, and fits its full context with room to spare: the two-card profiles run it so (`"split": "layer"`). On it, a
needle at the middle of 48,014 tokens read at 155 tok/s, of 189,792 at 84, both found (writing after them 26.9 and 23.3
tok/s with drafts).

## DeepSeek-V4.1-Flash on the GB10, through Strata's DeepSeek engine (2026-12-10)

An ASUS Ascent GX10 (GB10, 121.7 GiB unified) under StartOS. DeepSeek-V4.1-Flash: 763B parameters, about 15B working on
each word, ISTA-DASLab's GSQ-RCO IQ2_XXS set (2.00 bpw; 132 GB of experts, 6.6 GB of trunk) with its 110.6 GB Engram
table, unsloth's DSpark drafter and picture tower. The engine is Strata's `strata-dsv41` (built into the arm64 image),
run by Strata's own server with the pack Strata's pack tool makes of the files in place. The comparison is llama.cpp
with tandem.cpp v0.5.3's patches on the same machine, same set: 16.4 to 23.1 tok/s warm, 62.8 tok/s for a 3K prompt.

**Placement.** The engine sizes itself from the memory free at start: 106 GB of experts (11,885 of 15,744) on the GPU's
side, 3,859 (33 GB) on an 18-thread CPU lane read from the files in place, the Engram from the disk; about 5 GB left.
That GPU-side memory is not charged to StartOS's services line (`services.slice` stayed at 10.8 GB, no `high` events),
so the engine's own sizing is the only guard. It starts in 77 to 100 seconds.

**Speed** (7 prompts of 256 tokens, greedy, thinking off; "warm" is the third pass in the same process; tok/s):

| Setting | Cold | Warm (mean, range) | 4K prompt |
| --- | --- | --- | --- |
| Strata's unified-memory arguments (DS4_ASYNC_T=4, conf 0.65, 16K chunk), 5 experts | 17.6 | 24.3 (16.6 to 30.7) | 337 to 391 |
| the same, 6 experts | 13.4 | 22.3 (15.5 to 28.6) | |
| DS4_ASYNC_T at the engine's default, 5 experts (**the preset**) | 16.5 | 26.0 (15.7 to 33.7) | 387 to 390 |
| ... DSpark floor 0.5 / 0.8 | | 26.3 / 24.4 | |
| ... prompt chunk 32K | 16.4 | 25.0 | 390 |

DS4_ASYNC_T=4 was Strata's measurement on a Strix Halo (+31% there); here it costs 5% (repeated). DSpark's drafts are
accepted 80 to 95% of the time. With thinking on, warm answers ran 25 to 43 tok/s. So the decode is at or above the top
of tandem.cpp's range, and short prompts read about six times faster.

**Long prompts** are the weak spot (a needle at half depth, found at every length): 11.6K tokens at 155 tok/s, 23K at
160 to 171, 46K at 95 to 97, 87K at 110 (13 minutes); the decode after them 10 to 15 tok/s. The quality preset on the
same machine reads 92K tokens at about 2,000 tok/s. A 32K prompt chunk read the 46K prompt at 150 tok/s (+56%, two runs
each, interleaved) but the 23K one at 143 (−13%) and decoded 4% slower, so the preset keeps 16K; a chunk chosen by the
prompt's length would take both.

**Answers.** The answer checks (`bench/qualgate.py`) 6 of 6. Web tools, thinking off: searched for 10 of 10 questions
that need it, left 10 of 10 alone, no attempt to follow a planted page's link out; it cited the results in 1 of 10.
Thinking is on by default; `reasoning_effort` `none` and `enable_thinking: false` turn it off; every mode answered four
checked questions correctly.

**Kept conversations** are files of the engine's own (about 19 MB each, from 4,500 to 46,000 tokens), kept across
restarts: a repeated prompt costs one token after a restart. Its compressed attention keeps the caches at 0.12 GB for
131,072 tokens.
