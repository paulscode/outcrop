#!/bin/bash
# build-llama-server.sh [SRC_DIR]  - build llama.cpp's server (llama-server) at the commit setup/pins.env pins, for the
# dense model of the two-card profiles, and install it as $OUTCROP_HOME/bin/llama-server.
#
# Built for the Quadro M6000 / Tesla M40 (CUDA arch 52; LLAMA_SERVER_CUDA_ARCH changes it), with llama.cpp's tensor
# split (NCCL, when the toolkit has it) and MTP drafts, and a CPU side for any AVX2 CPU.  The ggml libraries are linked in;
# the binary needs the CUDA runtime and cuBLAS (and libnccl, libgomp) at run time.  SRC_DIR defaults to
# $OUTCROP_HOME/src/llama.cpp-server.  Finished builds are kept: a second run at the same commit only installs.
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
if [ ! -x "$SRC/build-outcrop/bin/llama-server" ]; then
  cmake -S "$SRC" -B "$SRC/build-outcrop" -G Ninja -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=ON \
    -DCMAKE_CUDA_ARCHITECTURES="${LLAMA_SERVER_CUDA_ARCH:-52}" -DGGML_NATIVE=OFF -DGGML_AVX=ON -DGGML_AVX2=ON \
    -DGGML_FMA=ON -DGGML_F16C=ON -DGGML_AVX512=OFF -DBUILD_SHARED_LIBS=OFF -DLLAMA_CURL=OFF -DLLAMA_OPENSSL=OFF \
    -DLLAMA_BUILD_TESTS=OFF >> "$LOG" 2>&1 || fail
  cmake --build "$SRC/build-outcrop" --target llama-server -j"$(nproc)" >> "$LOG" 2>&1 || fail
fi
install -m 755 "$SRC/build-outcrop/bin/llama-server" "$OUTCROP_HOME/bin/llama-server"
echo "llama-server ${LLAMA_SERVER_COMMIT:0:7} installed as $OUTCROP_HOME/bin/llama-server"
