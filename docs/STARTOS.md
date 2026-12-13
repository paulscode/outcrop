# Outcrop on StartOS

Outcrop runs on [StartOS](https://start9.com) 0.4.3 and later as a service you install from the StartOS marketplace
(the paulscode registry) or by sideloading its `.s9pk`. This page says what you need, what the first start does, and
what is different from an install on Ubuntu with `./setup.sh`.

## What you need

Either of two kinds of machine:

| | Quadro M6000 or Tesla M40 (x86-64) | NVIDIA GB10 (arm64) |
| --- | --- | --- |
| Examples | a workstation or server with the card | DGX Spark, ASUS Ascent GX10 |
| GPU | Quadro M6000 24 GB, or Tesla M40 24 GB (the same chip, not tested yet) | GB10 with 128 GB of unified memory |
| Driver | [startos-nvidia-legacy](https://github.com/paulscode/startos-nvidia-legacy): StartOS's own NVIDIA edition supports only newer cards | comes with StartOS |
| CPU | x86-64 with AVX2 (Intel Haswell, AMD Zen and newer) | the GB10's own |
| RAM | 32 GB or more (see "Memory" below) | the 128 GB it has |
| Disk | about 120 to 150 GB for the boot preset's model, more for each model you switch to ("Models to keep" below): 245 GB (32 GB of RAM, one card) to 385 GB (64 GB and more, two cards) for every one | about 100 GB for the boot preset's model; 340 GB with DeepSeek's |
| Presets | speed, balanced and quality, by RAM, and qwen4 (Qwen4-35B-A3B); dense on two cards | quality (IQ3_S) with a 262K context, and deepseek (DeepSeek-V4.1-Flash) |

StartOS offers Outcrop only to servers with such a GPU, CPU and RAM, and each architecture gets its own package. A
sideloaded package installs anywhere, but its engine starts only on hardware a [profile](PROFILES.md) fits; the
**Engine** health check says why when it does not.

## Install and first start

1. Install Outcrop. It chooses a random console password; the **Console password** action shows it (masked, with a
   copy button), and **Configure** changes it.
2. Start the service. The first start downloads the model files for your hardware profile, checks them, and prepares
   them: for the boot preset, about 75 GB to download with 32 GB of RAM (110 GB on the disk once prepared) or about
   92 GB on a GB10, from about 20 minutes to several hours
   depending on your internet. The other presets' models download when you first switch to them ("Models to keep"
   below). The
   **Models** health check shows the file it is on. An interrupted download resumes where it stopped. When the disk is
   too small for every model pack of the profile and Models to keep is set to all, Outcrop goes back to lazy (each
   model downloads when first chosen, and nothing is deleted), and a notification says so.
3. While it downloads, open the **Web console**, sign in with that password, and make a token for each app
   on the **Connect** page. When the models are ready the engine starts by itself; the **Engine** health check says
   when it answers.

## Connecting apps

| Interface (in StartOS) | Address | Use |
| --- | --- | --- |
| OpenAI and Anthropic API | `http://YOUR-SERVER.local:8080` | OpenAI apps add `/v1`; Anthropic apps use it as it is |
| Ollama API | `http://YOUR-SERVER.local:11434` | Ollama apps |
| OpenAI and Anthropic API (HTTPS) | the HTTPS address StartOS shows | apps that can trust StartOS's root certificate |
| Web console | the HTTPS address StartOS shows | your browser |

Every app needs a token, as on Ubuntu. The two plain-HTTP API ports are the ones most apps expect, and on them Outcrop
sees each app's own address, so a token can be limited to the address of the device that uses it.

**Pairing** (Connect → Pair a device in the console) works on StartOS as on Ubuntu, with one difference: inside its
container Outcrop cannot see your LAN's subnet, so a paired token is always limited to the computer's own address. A
computer whose address changes is paired again, or its token's networks widened on Access. There is no StartOS action
that opens pairing: open it in the console, or with `outcrop pair open` from the server over SSH
(`sudo start-cli package attach outcrop --name outcrop --user outcrop -- outcrop pair open`).

**HTTPS for apps:** the API's HTTPS interface uses StartOS's certificate, which chains to your StartOS server's root
CA. Outcrop asks StartOS for that root at every start and serves it at `http://YOUR-SERVER.local:8080/v1/outcrop/ca.crt`;
`/health` lists the port StartOS assigned to the interface's `.local` name (it can change), and a paired computer gets
the port for the name it paired under, with the root's fingerprint. StartOS 0.4.2.1 gives every name of an interface
(its `.local` name, its IP addresses) the same HTTPS port: the port is per interface, not per name. Outcrop still
keeps one port per name, which gives the same answer there. The root Outcrop serves is StartOS's own root CA, byte for
byte (the one in `/usr/local/share/ca-certificates/startos-root-ca.crt` on the server, with the fingerprint StartOS
gives as its `caFingerprint`). It is not name-constrained: it can sign for any site, so trust it on a computer only as
the CA of its requests to this server. The Connect page shows the fingerprint, and `outcrop console ca` on the server
prints the root and its fingerprint. If StartOS does not give the root, the route answers 404 and the Connect page
says so: download the root CA from StartOS itself and trust it on the computer.

**Where the console is:** `/health`'s `console` gives an app the web console's HTTPS address on the name it asked under,
with the port StartOS assigned to the "Web console" interface for that name (Outcrop learns them at every start, as for
the API's HTTPS). For a name StartOS did not list there, `/health` leaves `console` out. `/health`'s `startos` gives
StartOS's own interface as `https://NAME/` for the server's `.local` name and private IP addresses (never a domain, a
Tor address or a public address). The SDK does not expose that address; checked on StartOS 0.4.2.1, the dashboard is
at `https://NAME/` for the server's `.local` name, its private IPv4 address and its ULA IPv6 address
([CHAT-API.md](CHAT-API.md#where-the-console-is-for-apps)).

Checked on StartOS 0.4.2.1: `sdk.getRootCa` returns the root that signs the HTTPS interface's certificate, StartOS's
own root CA; one HTTPS port per interface for all of its names; StartOS's dashboard at `https://NAME/` for the `.local`
name and private addresses; `outcrop pair open` through `start-cli package attach`. Not yet checked (written against
the SDK 4.1.0's types and source only): that an address entry without a port means 443.

## What is different from Ubuntu

- **Security of the server itself** (firewall, SSH, updates) is StartOS's. The console's Security page checks only what
  Outcrop secures: tokens, the API, the console's HTTPS.
- **HTTPS** for the console comes from StartOS, with StartOS's certificate. There is no `http://YOUR-SERVER.local/ca`
  page: trust StartOS's root CA on your devices instead (StartOS's own docs show how).
- **No desktop**: `outcrop desktop` and `outcrop console tls` are for Ubuntu servers. `outcrop console ca` prints
  StartOS's root CA (the one the API's HTTPS port uses) and its fingerprint.
- **Memory.** StartOS keeps a share of the RAM for itself and starts reclaiming its services' memory at about 90% of
  the rest. Outcrop stays below that line, so it has a few GiB less than on Ubuntu: about 25 GiB of 32 GB, and about
  52 GiB of 64 GB. With 64 GB, the `quality` preset therefore runs in low-RAM mode, reading some of its model from
  disk, where on Ubuntu it would hold it all in RAM; a fast SSD matters more. On a GB10 the line is at about 108 GiB
  and Outcrop uses about 64, the whole 262K context included.
- **Other services share that line.** StartOS draws one memory line for all of its services together. Outcrop sizes
  itself from what is free when a preset starts; a service that grows afterwards can push everything past the line,
  and then every service slows to a crawl. With 32 GB, give Outcrop the server to itself, or keep the other services
  small.
- **Locked memory.** StartOS does not let a service lock more than 8 MiB of RAM. Outcrop works without it, and the
  engine's GPU transfers are not affected; a few percent of speed may be lost. On a GB10 this keeps the n-gram table on
  the SSD, which measured no slower there: the page cache holds it.
- **Backups** keep your settings, tokens, chats and logs, not the models (hundreds of GB). After a restore they are
  downloaded again on the next start.
- **The command line**: `outcrop` works inside the service, for example from the server over SSH:
  `sudo start-cli package attach outcrop --name outcrop --user outcrop -- outcrop status`.

## The dense preset (two cards)

A server with two M6000s (or M40s) also gets `dense`: Qwen3.8-27B through llama.cpp, both cards on every layer, 22 to 35
tok/s with drafts and its full 262K context, needing almost no RAM; long prompts read 3 to 5 times slower than with the
Flash-Next presets. Its files (about 32 GB) download when you first switch to it. **Configure** has **Dense model:
conversations at once**: one at a time with drafts (the default), or four at once without them. While it runs, the
Overview shows the two cards working together, each step of the drafts, and how deep the conversation is.
A two-card server set up with an earlier version gets the preset with **Update hardware settings**.

## The qwen4 preset (every M6000 server)

Every M6000 server also gets `qwen4`: Qwen4-35B-A3B through the same llama.cpp server, 35 to 52 tok/s with drafts from
its own MTP head, the quickest of the presets to a correct answer in our tests. On one card it has 131,072 tokens of
context; on two, each card takes half its layers and it has its full 262,144 at the same speed. It reads long prompts
more slowly than the Flash-Next presets (84 to 109 tok/s past 100K tokens) and needs little RAM: its 11.5 GB n-gram
table is read from the disk as it goes. Its files (about 33 GB) download when you first switch to it. A server set up with an
earlier version gets the preset with **Update hardware settings**.

## The deepseek preset (the GB10)

A GB10 also gets `deepseek`: DeepSeek-V4.1-Flash, a far larger model (763B parameters) at 2 bits/weight, through
Strata's own DeepSeek engine. It writes 16 to 34 tok/s once warm (more slowly for the first answers after it starts) and
reads short prompts at about 390 tok/s (long ones far more slowly: about 100 tok/s past 40,000 tokens), with 131,072
tokens of context and pictures. It takes the whole memory, reading what
does not fit from the disk, and its files are a 242 GB download, made when you first switch to it ("Models to keep"
below). A GB10 set up with an earlier version gets the preset with **Update
hardware settings**.

## The model at start, and apps switching it

**Configure** has two choices about which model runs:

- **Model at start**: the preset Outcrop runs when it starts, and so its model (on a two-card server, a Flash-Next preset
  or the dense one). It is the boot preset the console's Presets page and `outcrop default` set, and Configure shows
  what any of them chose last. It takes effect at the next start; nothing restarts when you change it. With **Models to
  keep** set to Only the model that runs, that start downloads its pack and removes the old one.
- **Apps may switch the model**: off by default ("No: only the console switches it"). When on ("When nobody else is
  using it"), an app whose token has the `switch` scope (a pairing can ask for it; you see it and can leave it out when
  you approve) may switch the model, and only when no answer is running and nobody else has used the server in the last
  5 minutes ([CHAT-API.md](CHAT-API.md#an-app-switches-the-model-for-apps)). It applies at once; nothing restarts. It
  is the console's Settings choice of the same name, and `outcrop setting app_switch`.

An app's switch never changes the Model at start: after a restart, or an update of Outcrop, the server runs the Model at
start again.

## Models to keep

Each preset runs a model pack: with its prepared files, about 77 GB for `speed`'s, 94 GB for `balanced`'s and 109 GB for
`quality`'s, beside 35 GB that the Flash-Next packs share; 33 GB for Qwen4's and 242 GB for DeepSeek's. **Configure**
has **Models to keep**:

- **Each model as it is first chosen, then kept** (the default): the first start downloads the boot preset's model.
  Switching to another preset in the console (or with `outcrop switch`) downloads its model first: the model that runs
  keeps answering, the Presets page shows the download (and can stop it), and the switch is made when it ends. Every
  model downloaded stays, so switching back takes a minute or two. When the disk cannot hold the next one, the switch is
  refused, naming the kept models you could remove (**Remove model** on the Presets page, `outcrop models remove PACK`).
- **Only the model that runs**, for a small disk (about 120 GB with `speed`): a switch downloads the new model and
  deletes the old one, and the preset switched to becomes the **Model at start**. When the disk cannot hold both during
  the download, the old model is stopped and deleted first, so nothing answers until the download ends; the console says
  so before you confirm.
- **Every model of the hardware profile**: all of them download in the background after the boot preset starts, as far
  as the disk holds them, and again when an update or new hardware adds a preset.

An app allowed to switch the model never starts a download: a switch it asks for to a model that is not on the disk is
refused. A download stopped part way resumes when that preset is chosen again. `outcrop models` lists the models, their
sizes and a download under way.

## When the RAM or the GPU changes

The presets come from the [hardware profile](PROFILES.md) that fitted the server at the first start, and stay until a
profile is applied again. Before every start, Outcrop compares it with the profile that fits now:

- **Less RAM** (a stick removed or failed): Outcrop moves to the profile that fits before any preset starts, since a
  profile made for more RAM can promise more than fits (a bigger conversation cache, the million-token presets). It
  needs no download. Your settings are kept; a boot preset the smaller profile does not have becomes its default. A
  notification and an alert in the console say what changed.
- **A card taken out of a two-card server** is handled the same way: Outcrop moves to the one-card profile.
- **More RAM, a second card, or another GPU**: a task on Outcrop's page offers the profile that fits, and the console shows an alert
  (on Telegram too, if you use it). **Update hardware settings** takes it, and restarts Outcrop for you. A model the new profile adds (the 64 GB
  profile adds `quality`'s, about 110 GB) downloads when you first switch to it, or at that start with Models to keep set
  to Every model.

Measured on one server with 32 to 128 GB ([FINDINGS.md](FINDINGS.md)): going from 32 to 48 GB made `balanced` about
25% faster, since its experts then stay in RAM; 64 GB adds `quality`; more than that makes no preset faster, but
shortens switches and adds the million-token presets at 128 GB.

## Updating

Install the new version from the marketplace, or sideload it. The models are kept; only what changed is applied.

A change to a hardware profile's presets reaches a server set up before it only with **Update hardware settings**, which
keeps your own choices: from 0.2.0, `speed`'s 8 GiB conversation cache on a 64 GB server
([PROFILES.md](PROFILES.md)), as 0.1.0.4's `dense` preset on a two-card one.

A stop, update or restart waits for every health check to finish first, so each check is given one minute: one that
has not answered by then (a command in the service's container still waiting on its files) is left behind. It shows
its last result twice more, then reads _This check has not finished after one minute_ (starting, not failure), and its
answer is shown again once it comes. Before 0.1.0.1, one check that never answered could hold up the stop for good.
