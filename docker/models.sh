#!/bin/bash
# models.sh [boot|rest]  - (StartOS) download and prepare the models of this machine's profile: setup/install.sh's steps
# 6 and 7, with the same scripts.  Hours the first time; after that every finished file is skipped in seconds.
#   boot  (the outcrop-models unit, which the engine's start waits for) the boot preset's pack only, so it answers first
#   rest  (outcrop-models-more, after the boot preset has started) with Models to keep at all, every other pack of the
#         profile the disk holds, in the background (lazy and one download another preset's when it is switched to)
set -euo pipefail
PHASE=${1:-boot}
case $PHASE in boot|rest) ;; *) echo "models.sh boot|rest" >&2; exit 2 ;; esac
if [ "$PHASE" = rest ]; then          # the other presets' models, beside the boot preset that answers: low priority
  renice -n 10 -p $$ > /dev/null 2>&1 || true
  ionice -c3 -p $$ > /dev/null 2>&1 || true
fi
P=$(cd "$(dirname "$0")/.." && pwd)
: "${OUTCROP_HOME:?}"
# the packs to download now (lib/profiles.py packs_in_order): the boot preset's, then (all) the profile's others that fit;
# with Models to keep at one, the files of the other packs go first, to make room
read -r Q8 PACKS < <(PHASE=$PHASE PYTHONPATH="$P/lib" python3 -c 'import os, profiles as P
c = P.current() or {}
q8 = P.compose(c["profile"]["name"]).get("common", {}).get("q8_dense", True)
if os.environ["PHASE"] == "boot":
    for gone in P.remove_unwanted(c):
        print(f"== removed the {gone} pack (Models to keep: only the model that runs)", file=__import__("sys").stderr)
first, rest = P.packs_in_order(c)
print(int(bool(q8)), " ".join(first if os.environ["PHASE"] == "boot" else rest))')
if [ -z "$PACKS" ]; then echo "== no other packs to download"; echo "== models ready"; exit 0; fi
if [ "$PHASE" = boot ]; then
  # room for the boot preset's model, said plainly (a full disk would stop the download part way)
  PACKS=$PACKS PYTHONPATH="$P/lib" python3 -c 'import os, sys, profiles as P
c = P.current() or {}
for p in os.environ["PACKS"].split():
    need, free = P.pack_need_gb(c, p), P.disk_free_gb() - P.DISK_SPARE_GB
    if not P.pack_ready(p) and need > free:
        sys.exit(f"NOT DONE: the boot preset needs the {p} model (about {need} GB more) and the disk has {max(0, free)} GB "
                 "free: free some space, remove a model (outcrop models remove PACK), or choose another Model at start")'
fi
# Flash-Next's shared files (its picture encoder, Strata's MTP draft layer) only when a Flash-Next pack is kept: the
# llama.cpp models (dense-*, qwen4-*) and DeepSeek (dsv41-*, its own tower and drafter) need neither
SHARED=""
for p in $PACKS; do case $p in dense-*|qwen4-*|dsv41-*) ;; *) SHARED=1 ;; esac; done
echo "== the packs $([ "$PHASE" = boot ] && echo "the boot preset needs" || echo "of the other presets"): $PACKS${SHARED:+, the n-gram table and the picture encoder}"
# shellcheck disable=SC2086
"$P/setup/download-models.sh" $PACKS ${SHARED:+vision}
echo "== preparing the packs${SHARED:+: MTP draft layer, native expert index}$([ -n "$SHARED" ] && [ "$Q8" = 1 ] && echo ", Q8_0 dense copies")"
# shellcheck disable=SC2086
OUTCROP_Q8_DENSE=$Q8 "$P/setup/prep-packs.sh" ${SHARED:+mtp} $PACKS
echo "== models ready"
