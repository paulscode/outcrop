#!/bin/bash
# download-models.sh [pack ...]  - fetch Qwen3.8-Flash-Next GSQ-RCO packs from ISTA-DASLab at a pinned revision, then check SHA-256.
#
#   Packs: q2_0 iq3_xxs iq3_s iq2_xs vision, dense-q8 (Qwen3.8-27B at Q8_0 and its MTP draft layer, for the two-card
#   profiles' dense preset: from DENSE_HF_REPO, into models/dense) and qwen4-iq4 (Qwen4-35B-A3B at UD-IQ4_XS, its engram
#   shard and picture encoder, for the M6000 profiles' qwen4 preset: from QWEN4_HF_REPO, into models/qwen4) and dsv41-iq2
#   (DeepSeek-V4.1-Flash at ISTA-DASLab's 2.00 bpw with its Engram table, DSpark drafter, picture tower and the Engram's
#   metadata, for the GB10 profile's deepseek preset: from DSV41_HF_REPO and DSV41_UNSLOTH_REPO, into models/dsv41; 241 GB).
#   Default: q2_0 iq3_xxs iq3_s vision.
#   The 28.8 GB n-gram shard (file 2 of 2) is identical in every pack, so it is fetched once into models/ngram and linked.
set -u
OUTCROP_HOME=${OUTCROP_HOME:-$HOME/.outcrop}
# the revision and the SHA-256 values: setup/pins.env
# shellcheck source=pins.env
. "$(dirname "$0")/pins.env"
BASE=https://huggingface.co/$HF_REPO/resolve/$HF_REV
NGRAM=Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf
declare -A SHA=(
  [ngram]=$SHA256_NGRAM
  [Q2_0]=$SHA256_Q2_0
  [IQ2_XS]=$SHA256_IQ2_XS
  [IQ3_XXS]=$SHA256_IQ3_XXS
  [IQ3_S]=$SHA256_IQ3_S
  [vision]=$SHA256_VISION
)
M=$OUTCROP_HOME/models
mkdir -p "$M/ngram" "$M/vision"
# one download at a time (the start's, a switch's): another waits, then finds the files checked and skips them
exec 9>"$M/.download.lock"
flock -n 9 || { echo "waiting: another model download runs (outcrop models shows it); this goes on when it ends" >&2; flock 9; }

fetch() {  # dir name url sha
  local d=$1 n=$2 u=$3 s=$4
  if [ -f "$d/$n.ok" ]; then echo "== $n already verified"; return 0; fi
  echo "== fetching $n"
  aria2c -x 16 -s 16 -k 64M -c --file-allocation=falloc --console-log-level=warn --summary-interval=60 \
    --max-tries=0 --retry-wait=10 --auto-file-renaming=false -d "$d" -o "$n" "$u" || { echo "FAILED $n"; return 1; }
  echo "== checking $n"
  if [ "$(sha256sum "$d/$n" | cut -d' ' -f1)" = "$s" ]; then touch "$d/$n.ok"; echo "OK $n"; return 0; fi
  # a bad copy would be taken as finished next time (the download resumes from its length): remove it
  rm -f "$d/$n" "$d/$n.aria2"
  echo "SHA MISMATCH $n: the file was damaged in transfer and is deleted; the next run downloads it again"; return 1
}

PACKS=${*:-q2_0 iq3_xxs iq3_s vision}
FAILED=""
# the n-gram shard only when a Flash-Next pack is wanted (the dense model and the picture encoder do without it)
for p in $PACKS; do
  case $p in vision|dense-*|qwen4-*|dsv41-*) ;; *) fetch "$M/ngram" "$NGRAM" "$BASE/Q2_0/$NGRAM" "${SHA[ngram]}" || exit 1; break ;; esac
done
DENSE_BASE=https://huggingface.co/$DENSE_HF_REPO/resolve/$DENSE_HF_REV
QWEN4_BASE=https://huggingface.co/$QWEN4_HF_REPO/resolve/$QWEN4_HF_REV
DSV41_BASE=https://huggingface.co/$DSV41_HF_REPO/resolve/$DSV41_HF_REV
DSV41_UBASE=https://huggingface.co/$DSV41_UNSLOTH_REPO/resolve/$DSV41_UNSLOTH_REV
for p in $PACKS; do
  case $p in
    dense-q8) mkdir -p "$M/dense"
       fetch "$M/dense" Qwen3.8-27B-Q8_0.gguf "$DENSE_BASE/Qwen3.8-27B-Q8_0.gguf" "$SHA256_DENSE_Q8_0" || { FAILED="$FAILED $p"; continue; }
       fetch "$M/dense" mtp-Qwen3.8-27B-Q8_0.gguf "$DENSE_BASE/mtp-Qwen3.8-27B-Q8_0.gguf" "$SHA256_DENSE_MTP_Q8_0" \
         || { FAILED="$FAILED $p"; continue; }
       # its picture encoder (run on the CPU: the cards are full with the model and its drafts)
       fetch "$M/dense" mmproj-Qwen3.8-27B-Q8_0.gguf "$DENSE_BASE/mmproj-Qwen3.8-27B-Q8_0.gguf" "$SHA256_DENSE_MMPROJ_Q8_0" \
         || FAILED="$FAILED $p" ;;
    qwen4-iq4) mkdir -p "$M/qwen4"
       Q4S=Qwen4-35B-A3B-UD-IQ4_XS
       fetch "$M/qwen4" "$Q4S-00001-of-00002.gguf" "$QWEN4_BASE/UD-IQ4_XS/$Q4S-00001-of-00002.gguf" "$SHA256_QWEN4_IQ4_XS_1" \
         || { FAILED="$FAILED $p"; continue; }
       # the engram (llama.cpp finds it by its split name, beside shard 1)
       fetch "$M/qwen4" "$Q4S-00002-of-00002.gguf" "$QWEN4_BASE/UD-IQ4_XS/$Q4S-00002-of-00002.gguf" "$SHA256_QWEN4_IQ4_XS_2" \
         || { FAILED="$FAILED $p"; continue; }
       fetch "$M/qwen4" mmproj-Qwen4-35B-A3B-F16.gguf "$QWEN4_BASE/mmproj-F16.gguf" "$SHA256_QWEN4_MMPROJ_F16" \
         || FAILED="$FAILED $p" ;;
    dsv41-iq2) mkdir -p "$M/dsv41"
       D4S=DeepSeek-V4.1-Flash-1017-GSQ-RCO-IQ2_XXS
       D4OK=1
       for i in 1 2 3 4 5; do
         v=SHA256_DSV41_IQ2_XXS_$i
         fetch "$M/dsv41" "$D4S-0000$i-of-00006.gguf" "$DSV41_BASE/$D4S-0000$i-of-00006.gguf" "${!v}" || { D4OK=; break; }
       done
       [ -n "$D4OK" ] || { FAILED="$FAILED $p"; continue; }
       # the Engram table (the set's file 6, 110.6 GB): read from the disk as the model runs, never held in memory
       fetch "$M/dsv41" DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf "$DSV41_BASE/DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf" \
         "$SHA256_DSV41_ENGRAM" || { FAILED="$FAILED $p"; continue; }
       fetch "$M/dsv41" DeepSeek-V4.1-Flash-1017-UD-Q8_K_XL-00001-of-00009.gguf \
         "$DSV41_UBASE/UD-Q8_K_XL/DeepSeek-V4.1-Flash-1017-UD-Q8_K_XL-00001-of-00009.gguf" "$SHA256_DSV41_ENGRAM_META" \
         || { FAILED="$FAILED $p"; continue; }
       fetch "$M/dsv41" dspark-DeepSeek-V4.1-Flash-1017-Q8_0.gguf "$DSV41_UBASE/dspark-DeepSeek-V4.1-Flash-1017-Q8_0.gguf" \
         "$SHA256_DSV41_DSPARK" || { FAILED="$FAILED $p"; continue; }
       fetch "$M/dsv41" mmproj-BF16.gguf "$DSV41_UBASE/mmproj-BF16.gguf" "$SHA256_DSV41_MMPROJ" || FAILED="$FAILED $p" ;;
    vision) fetch "$M/vision" mmproj-Qwen3.8-Flash-Next-BF16.gguf "$BASE/mmproj-Qwen3.8-Flash-Next-BF16.gguf" "${SHA[vision]}" || FAILED="$FAILED vision" ;;
    *) Q=$(echo "$p" | tr a-z A-Z); mkdir -p "$M/$Q"
       S1=Qwen3.8-Flash-Next-GSQ-RCO-$Q-00001-of-00002.gguf
       fetch "$M/$Q" "$S1" "$BASE/$Q/$S1" "${SHA[$Q]}" || { FAILED="$FAILED $p"; continue; }
       ln -sf "../ngram/$NGRAM" "$M/$Q/Qwen3.8-Flash-Next-GSQ-RCO-$Q-00002-of-00002.gguf" ;;
  esac
done
if [ -n "$FAILED" ]; then echo "NOT DONE:$FAILED (run it again: finished files are skipped)"; exit 1; fi
echo ALL_DONE
