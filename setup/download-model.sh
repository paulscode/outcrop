#!/bin/bash
# download-model.sh PRESET  - download and prepare the model pack preset PRESET runs, then finish the switch that asked
# for it: the outcrop-download@PRESET unit (systemd on Ubuntu, Outcrop's supervisor on StartOS), started by a switch to a
# preset whose model is not on the disk (lib/outcrop_control.py request_download).  The install's own scripts: every
# finished file is skipped, an interrupted download resumes.  Flash-Next's shared files (the n-gram table, the picture
# encoder, Strata's MTP draft layer) come with a Flash-Next pack when they are not there yet.
set -euo pipefail
PRESET=${1:?usage: download-model.sh PRESET}
case $PRESET in *[!a-z0-9-]*|"") echo "not a preset name: $PRESET" >&2; exit 2 ;; esac
# beside a model that answers: a low CPU and disk priority (Ubuntu's unit sets them too; the StartOS supervisor does not)
renice -n 10 -p $$ > /dev/null 2>&1 || true
ionice -c3 -p $$ > /dev/null 2>&1 || true
P=$(cd "$(dirname "$0")/.." && pwd)
: "${OUTCROP_HOME:=$HOME/.outcrop}"
export OUTCROP_HOME
# (a lookup that fails reads as no pack: the plain message below, after Python's own lines)
read -r Q8 PACK < <(PRESET=$PRESET PYTHONPATH="$P/lib" python3 -c 'import os, profiles as P
c = P.current() or {}
q8 = P.compose(c["profile"]["name"]).get("common", {}).get("q8_dense", True)
pack = str(c["presets"][os.environ["PRESET"]]["pack"])
print(int(bool(q8)), pack if pack in P.PACK_GB else "")') || true
# a pack Outcrop knows (lib/profiles.py PACK_GB), and nothing else: presets.json is the service user's file
[ -n "${PACK:-}" ] || { echo "preset $PRESET is not in presets.json, its profile cannot be read, or its pack is not one Outcrop knows" >&2; exit 2; }
SHARED=""
case $PACK in dense-*|qwen4-*|dsv41-*) ;; *) SHARED=1 ;; esac
echo "== downloading the $PACK pack for $PRESET${SHARED:+ (with the shared files a Flash-Next pack needs)}"
# shellcheck disable=SC2086
"$P/setup/download-models.sh" "$PACK" ${SHARED:+vision}
echo "== preparing the $PACK pack"
# shellcheck disable=SC2086
OUTCROP_Q8_DENSE=$Q8 "$P/setup/prep-packs.sh" ${SHARED:+mtp} "$PACK"
echo "== $PACK ready"
# the switch that asked for it (unless another switch came since, or it was cancelled)
exec python3 "$P/bin/outcrop" download-done "$PRESET"
