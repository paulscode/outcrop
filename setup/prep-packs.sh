#!/bin/bash
# prep-packs.sh [mtp] [q2_0] [iq3_xxs] [iq3_s] ...  - turn downloaded GGUFs into what the tuned engine runs:
#   mtp      the model's MTP draft layer, fetched from Qwen's checkpoint (pinned, SHA-256 checked) and packed with Q2_0 experts
#   <pack>   the native expert index (iq_pack.py) and a copy of shard 1 whose dense projections and head are Q8_0 (q8_dense_gguf.py),
#            which the Maxwell GEMV path (STRATA_Q8_SM60) runs fastest.  Each step is skipped when its output exists.
#   dsv41-iq2  DeepSeek-V4.1-Flash's pack for strata-dsv41 (Strata's tools/dsv41/pack_gguf.py, its recipe for an ISTA-DAS
#            set: the files are referenced in place, a few MB written) and Strata's expert profile for the 2.00 bpw set
#   OUTCROP_Q8_DENSE=0  no Q8_0 copy (a profile whose GPU runs the pack as it is: the GB10)
set -euo pipefail
OUTCROP_HOME=${OUTCROP_HOME:-$HOME/.outcrop}
# the engine's sources and gguf-py: under $OUTCROP_HOME as setup/install.sh puts them, unless the environment says otherwise
# (the StartOS image keeps them under /opt)
S=${OUTCROP_STRATA:-$OUTCROP_HOME/src/Strata}
PY=$S/.venv/bin/python
export STRATA_GGUF_PY=${STRATA_GGUF_PY:-$OUTCROP_HOME/src/llama.cpp/gguf-py}
cd "$S"
# one preparation at a time (the start's, a switch's download): another waits, then finds the outputs and skips them
mkdir -p "$OUTCROP_HOME/data"
exec 9>"$OUTCROP_HOME/data/.prep.lock"
flock -n 9 || { echo "waiting: another model is being prepared (outcrop models shows it); this goes on when it ends" >&2; flock 9; }
for p in "$@"; do
  case $p in
    mtp)
      D=$OUTCROP_HOME/data/mtp
      [ -f "$D/mtp-q2_0.gguf" ] || { $PY tools/mtp_fetch.py fetch --out "$D" && $PY tools/mtp_pack.py --src "$D" --experts q2_0 --out "$D/mtp-q2_0.gguf"; }
      [ -d "$D/rt" ] || $PY tools/mtp_rt.py --gguf "$D/mtp-q2_0.gguf" --out "$D/rt"
      echo "PREP_DONE mtp" ;;
    dsv41-iq2)
      M=$OUTCROP_HOME/models/dsv41 P=$OUTCROP_HOME/data/packs/$p S4=DeepSeek-V4.1-Flash-1017-GSQ-RCO-IQ2_XXS
      for f in $S4-0000{1,2,3,4,5}-of-00006.gguf DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf \
               DeepSeek-V4.1-Flash-1017-UD-Q8_K_XL-00001-of-00009.gguf dspark-DeepSeek-V4.1-Flash-1017-Q8_0.gguf mmproj-BF16.gguf; do
        [ -f "$M/$f.ok" ] || { echo "PREP_FAILED $p: $M/$f is not downloaded and verified yet"; exit 1; }
      done
      if [ ! -f "$P/expert-profile.bin" ]; then
        rm -rf "$P.tmp"                  # a pack that stopped halfway starts over
        # the recipe as Strata's setup writes it (dsv41_pack_cmd): the drafter's noise token and markov rank are stated,
        # the ISTA-DAS files do not carry them; never --skip-tensors / --dense-override (they pack, and write garbage)
        $PY tools/dsv41/pack_gguf.py --model "$M" --shards $S4-0000{1,2,3,4,5}-of-00006.gguf \
          --engram "$M/DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf" --engram-meta "$M/DeepSeek-V4.1-Flash-1017-UD-Q8_K_XL-00001-of-00009.gguf" \
          --dspark-gguf "$M/dspark-DeepSeek-V4.1-Flash-1017-Q8_0.gguf" --dspark-noise-token 128799 --dspark-markov-rank 256 \
          --mmproj "$M/mmproj-BF16.gguf" --out "$P.tmp"
        cp data/dsv41/profile-2.00.bin "$P.tmp/expert-profile.bin"
        rm -rf "$P"; mv "$P.tmp" "$P"
      fi
      echo "PREP_DONE $p" ;;
    dense-*|qwen4-*)
      echo "PREP_DONE $p (a llama.cpp model: nothing to prepare)" ;;
    *)
      Q=$(echo "$p" | tr a-z A-Z)
      G=$OUTCROP_HOME/models/$Q/Qwen3.8-Flash-Next-GSQ-RCO-$Q-00001-of-00002.gguf
      [ -f "$G.ok" ] || { echo "PREP_FAILED $p: $G is not downloaded and verified yet"; exit 1; }
      [ -f "$OUTCROP_HOME/data/packs/$p/native_experts.txt" ] || $PY tools/iq_pack.py --gguf "$G" --out "$OUTCROP_HOME/data/packs/$p"
      if [ "${OUTCROP_Q8_DENSE:-1}" != 0 ] && [ ! -d "$OUTCROP_HOME/models/$Q-q8dense" ]; then
        rm -rf "$OUTCROP_HOME/models/$Q-q8dense.tmp"       # a conversion that stopped halfway starts over
        $PY tools/q8_dense_gguf.py "$G" "$OUTCROP_HOME/models/$Q-q8dense.tmp"
        mv "$OUTCROP_HOME/models/$Q-q8dense.tmp" "$OUTCROP_HOME/models/$Q-q8dense"
      fi
      echo "PREP_DONE $p" ;;
  esac
done
