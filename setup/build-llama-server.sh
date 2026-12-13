#!/bin/bash
# build-llama-server.sh [SRC_DIR]  - build llama.cpp's server (llama-server) at the commit setup/pins.env pins, for the
# dense model of the two-card profiles, and install it as $OUTCROP_HOME/bin/llama-server.
#
# Built for the Quadro M6000 / Tesla M40 (CUDA arch 52; LLAMA_SERVER_CUDA_ARCH changes it), with llama.cpp's tensor
# split (NCCL, when the toolkit has it) and MTP drafts, and a CPU side for any AVX2 CPU.  The ggml libraries are linked in;
# the binary needs the CUDA runtime and cuBLAS (and libnccl, libgomp) at run time.  SRC_DIR defaults to
# $OUTCROP_HOME/src/llama.cpp-server.  Finished builds are kept: a second run at the same commit only installs.
# Outcrop's two llama.cpp patches for Maxwell are applied to the checkout (they change nothing on other GPUs):
# patch_llama_dp4a.py (dp4a as four vmad) and patch_llama_mmvq_maxwell.py (the mat-vec's warps and rows for one token).
# A change to either rebuilds from a clean checkout.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=pins.env
. "$HERE/pins.env"
OUTCROP_HOME=${OUTCROP_HOME:-$HOME/.outcrop}
SRC=${1:-$OUTCROP_HOME/src/llama.cpp-server}
LOG=$OUTCROP_HOME/logs/build-llama-server.log
mkdir -p "$OUTCROP_HOME/logs" "$OUTCROP_HOME/bin"
fail() { echo "building llama-server failed; the end of $LOG:"; tail -n 40 "$LOG"; exit 1; }
if [ ! -d "$SRC/.git" ]; then
  rm -rf "$SRC"
  git init -q "$SRC"
  git -C "$SRC" remote add origin https://github.com/ggml-org/llama.cpp
fi
if [ "$(git -C "$SRC" rev-parse HEAD 2>/dev/null || true)" != "$LLAMA_SERVER_COMMIT" ]; then
  git -C "$SRC" fetch -q --depth 1 origin "$LLAMA_SERVER_COMMIT" > "$LOG" 2>&1 || fail
  git -C "$SRC" checkout -q --force FETCH_HEAD >> "$LOG" 2>&1 || fail
  rm -rf "$SRC/build-outcrop"
fi
PATCHES=$(cat "$HERE/patch_llama_dp4a.py" "$HERE/patch_llama_mmvq_maxwell.py" | sha256sum | cut -c1-16)
if [ "$(cat "$SRC/build-outcrop/.outcrop-patches" 2>/dev/null || true)" != "$PATCHES" ]; then
  git -C "$SRC" checkout -q --force HEAD -- . >> "$LOG" 2>&1 || fail
  { python3 "$HERE/patch_llama_dp4a.py" "$SRC/ggml/src/ggml-cuda/common.cuh" &&
    python3 "$HERE/patch_llama_mmvq_maxwell.py" "$SRC/ggml/src/ggml-cuda/mmvq.cu"; } >> "$LOG" 2>&1 || fail
  rm -rf "$SRC/build-outcrop"
fi
if [ ! -x "$SRC/build-outcrop/bin/llama-server" ]; then
  # the CUDA compiler by its path, as build-engine.sh gives it: Ubuntu's toolkit is not on a non-login shell's PATH
  # (OUTCROP_CUDA: the image's /usr/local/cuda)
  NVCC=${OUTCROP_CUDA:-/usr/local/cuda-12.9}/bin/nvcc
  [ -x "$NVCC" ] || NVCC=$(command -v nvcc || echo /usr/local/cuda/bin/nvcc)
  cmake -S "$SRC" -B "$SRC/build-outcrop" -G Ninja -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=ON -DCMAKE_CUDA_COMPILER="$NVCC" \
    -DCMAKE_CUDA_ARCHITECTURES="${LLAMA_SERVER_CUDA_ARCH:-52}" -DGGML_NATIVE=OFF -DGGML_AVX=ON -DGGML_AVX2=ON \
    -DGGML_FMA=ON -DGGML_F16C=ON -DGGML_AVX512=OFF -DBUILD_SHARED_LIBS=OFF -DLLAMA_CURL=OFF -DLLAMA_OPENSSL=OFF \
    -DLLAMA_BUILD_TESTS=OFF >> "$LOG" 2>&1 || fail
  cmake --build "$SRC/build-outcrop" --target llama-server -j"$(nproc)" >> "$LOG" 2>&1 || fail
  echo "$PATCHES" > "$SRC/build-outcrop/.outcrop-patches"
fi
install -m 755 "$SRC/build-outcrop/bin/llama-server" "$OUTCROP_HOME/bin/llama-server"
echo "llama-server ${LLAMA_SERVER_COMMIT:0:7} installed as $OUTCROP_HOME/bin/llama-server"
