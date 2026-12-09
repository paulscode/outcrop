#!/usr/bin/env python3
"""llama.cpp's quantized mat-vec (mmvq.cu) with its own launch settings for Maxwell (sm_5x, no dp4a), measured on a
Quadro M6000 with Qwen4-35B-A3B and Qwen3.8-27B (internal_docs/qwen4-lab.md):

  - one token, K of a few blocks or more: 2 warps per block, 2 rows per block (the generic 4 warps, 1 row);
  - one token, small K (a row is covered in one pass, as the experts' down projection with K = 512): 1 warp, 4 rows
    (the generic 4 warps share 4 rows, and three of them have no blocks to read);
  - 2 to 4 tokens (MTP's checks of its drafts): 2 warps, 4 rows (the generic 4 warps, 2 rows).

Everything else on Maxwell keeps the generic table, and other GPUs are untouched (the table is chosen by the arch the
code was compiled for).  Used with patch_llama_dp4a.py: together a token about 1.25x as fast on the M6000.

    patch_llama_mmvq_maxwell.py ggml/src/ggml-cuda/mmvq.cu
"""
import sys

MARK = "MMVQ_PARAMETERS_MAXWELL"
EDITS = [
    # the table's id
    ("    MMVQ_PARAMETERS_GENERIC = 0,\n",
     "    MMVQ_PARAMETERS_GENERIC = 0,\n"
     "    MMVQ_PARAMETERS_MAXWELL,   // Outcrop: sm_5x (no dp4a), measured on a Quadro M6000\n"),
    # the device's choice: the last before the generic table
    ("#else\n    return MMVQ_PARAMETERS_GENERIC;\n#endif\n}\n",
     "#elif defined(__CUDA_ARCH__) && !defined(GGML_USE_HIP) && !defined(GGML_USE_MUSA) && __CUDA_ARCH__ < GGML_CUDA_CC_DP4A\n"
     "    return MMVQ_PARAMETERS_MAXWELL;\n"
     "#else\n    return MMVQ_PARAMETERS_GENERIC;\n#endif\n}\n"),
    # the host's choice, the same rule (the arch compiled for, as the kernels see it)
    ("    return MMVQ_PARAMETERS_GENERIC;\n}\n",
     "    if (GGML_CUDA_CC_IS_NVIDIA(cc) && ggml_cuda_highest_compiled_arch(cc) < GGML_CUDA_CC_DP4A) {\n"
     "        return MMVQ_PARAMETERS_MAXWELL;\n"
     "    }\n"
     "    return MMVQ_PARAMETERS_GENERIC;\n}\n"),
    ("static constexpr __host__ __device__ int calc_nwarps(ggml_type type, int ncols_dst, mmvq_parameter_table_id table_id, bool small_k = false, bool halve_iters = false) {\n",
     "// Outcrop: Maxwell's warps and rows per block: one token (K of several passes, small K), and 2 to 4 tokens.\n"
     "#define OUTCROP_MW_NWARPS    2\n"
     "#define OUTCROP_MW_ROWS      2\n"
     "#define OUTCROP_MW_SK_NWARPS 1\n"
     "#define OUTCROP_MW_SK_ROWS   4\n"
     "#define OUTCROP_MW_B_NWARPS  2\n"
     "#define OUTCROP_MW_B_ROWS    4\n"
     "\n"
     "static constexpr __host__ __device__ int calc_nwarps(ggml_type type, int ncols_dst, mmvq_parameter_table_id table_id, bool small_k = false, bool halve_iters = false) {\n"
     "    if (table_id == MMVQ_PARAMETERS_MAXWELL) {\n"
     "        if (ncols_dst == 1) {\n"
     "            return small_k ? OUTCROP_MW_SK_NWARPS : OUTCROP_MW_NWARPS;\n"
     "        }\n"
     "        if (ncols_dst <= 4) {\n"
     "            return OUTCROP_MW_B_NWARPS;\n"
     "        }\n"
     "        return calc_nwarps(type, ncols_dst, MMVQ_PARAMETERS_GENERIC, small_k, halve_iters);\n"
     "    }\n"),
    ("static constexpr __host__ __device__ int calc_rows_per_block(ggml_type type, int ncols_dst, int table_id, bool small_k = false, int nwarps = 1) {\n",
     "static constexpr __host__ __device__ int calc_rows_per_block(ggml_type type, int ncols_dst, int table_id, bool small_k = false, int nwarps = 1) {\n"
     "    if (table_id == MMVQ_PARAMETERS_MAXWELL) {\n"
     "        if (ncols_dst == 1) {\n"
     "            return small_k ? OUTCROP_MW_SK_ROWS : OUTCROP_MW_ROWS;\n"
     "        }\n"
     "        if (ncols_dst <= 4) {\n"
     "            return OUTCROP_MW_B_ROWS;\n"
     "        }\n"
     "        return calc_rows_per_block(type, ncols_dst, MMVQ_PARAMETERS_GENERIC, small_k, nwarps);\n"
     "    }\n"),
]

for p in sys.argv[1:]:
    s = open(p).read()
    if MARK in s:
        print("already", p)
        continue
    for old, new in EDITS:
        n = s.count(old)   # each anchor once (the device's "return MMVQ_PARAMETERS_GENERIC;" is followed by #endif)
        assert n == 1, (p, old[:60], n)
        s = s.replace(old, new, 1)
    open(p, "w").write(s)
    print("patched", p)
