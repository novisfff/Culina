#!/usr/bin/env bash
set -euo pipefail

# Build a single-threaded SIMD sherpa-onnx WASM binary containing both
# Keyword Spotting (KWS) and Silero VAD so iOS Safari stays within tab memory
# budgets without requiring SharedArrayBuffer / COOP / COEP headers.
#
# Usage:
#   OUT_DIR=frontend/public/voice-models/v1 ./scripts/build-sherpa-wasm-kws-vad.sh
#
# Environment variables:
#   SHERPA_ONNX_VERSION  Git tag of k2-fsa/sherpa-onnx (default: v1.12.7)
#   EMSDK_IMAGE          Pinned Emscripten SDK image (default: emscripten/emsdk:3.1.53)
#   OUT_DIR              Destination directory for sherpa-onnx-kws-vad.{js,wasm}

SHERPA_ONNX_VERSION="${SHERPA_ONNX_VERSION:-v1.12.7}"
EMSDK_IMAGE="${EMSDK_IMAGE:-emscripten/emsdk:3.1.53}"
OUT_DIR="${OUT_DIR:-frontend/public/voice-models/v1}"
BUILD_DIR="${BUILD_DIR:-tmp/sherpa-onnx-wasm-build}"

if ! command -v docker >/dev/null 2>&1; then
  echo "error: docker is required to build sherpa-onnx WASM reproducibly" >&2
  exit 1
fi

mkdir -p "$OUT_DIR" "$BUILD_DIR"
ABS_OUT_DIR="$(cd "$OUT_DIR" && pwd)"
ABS_BUILD_DIR="$(cd "$BUILD_DIR" && pwd)"

echo "[culina] Building single-threaded SIMD sherpa-onnx KWS+VAD WASM (${SHERPA_ONNX_VERSION}) -> ${ABS_OUT_DIR}"

docker run --rm -i \
  -v "${ABS_BUILD_DIR}:/build" \
  -v "${ABS_OUT_DIR}:/out" \
  -e "SHERPA_ONNX_VERSION=${SHERPA_ONNX_VERSION}" \
  "${EMSDK_IMAGE}" \
  bash -euo pipefail <<'EOS'
cd /build
if [ ! -d sherpa-onnx/.git ]; then
  git clone --depth 1 --branch "${SHERPA_ONNX_VERSION}" https://github.com/k2-fsa/sherpa-onnx.git
fi
cd sherpa-onnx
mkdir -p build-wasm-kws-vad
cd build-wasm-kws-vad

# Build pure C-API static libraries (single-threaded SIMD, no USE_PTHREADS,
# no --preload-file .data; models & keywords.txt are injected into MEMFS at runtime).
# Keeping SHERPA_ONNX_ENABLE_WASM_KWS/VAD=OFF avoids upstream demo CMakeLists
# asset assertions and preserves MEMFS keywords_file loading in C++.
emcmake cmake \
  -DCMAKE_BUILD_TYPE=Release \
  -DBUILD_SHARED_LIBS=OFF \
  -DSHERPA_ONNX_ENABLE_PYTHON=OFF \
  -DSHERPA_ONNX_ENABLE_TESTS=OFF \
  -DSHERPA_ONNX_ENABLE_CHECK=OFF \
  -DSHERPA_ONNX_ENABLE_PORTAUDIO=OFF \
  -DSHERPA_ONNX_ENABLE_JNI=OFF \
  -DSHERPA_ONNX_ENABLE_C_API=ON \
  -DSHERPA_ONNX_ENABLE_WEBSOCKET=OFF \
  -DSHERPA_ONNX_ENABLE_GPU=OFF \
  -DSHERPA_ONNX_ENABLE_TTS=OFF \
  -DSHERPA_ONNX_ENABLE_SPEAKER_DIARIZATION=OFF \
  -DSHERPA_ONNX_ENABLE_WASM=ON \
  -DSHERPA_ONNX_ENABLE_WASM_KWS=OFF \
  -DSHERPA_ONNX_ENABLE_WASM_VAD=OFF \
  -DSHERPA_ONNX_ENABLE_BINARY=OFF \
  -DCMAKE_C_FLAGS="-O3 -msimd128" \
  -DCMAKE_CXX_FLAGS="-O3 -msimd128" \
  ..

cmake --build . --target sherpa-onnx-c-api -j "$(nproc)"

# Compile the minimal CopyHeap + struct-size static_assert bridge expected by
# upstream wasm/kws/sherpa-onnx-kws.js and wasm/vad/sherpa-onnx-vad.js.
cat > culina_wasm_kws_vad_bridge.cc <<'EOF'
#include <algorithm>
#include <cstdint>
#include "sherpa-onnx/c-api/c-api.h"

extern "C" {
static_assert(sizeof(SherpaOnnxOnlineTransducerModelConfig) == 3 * 4, "");
static_assert(sizeof(SherpaOnnxOnlineParaformerModelConfig) == 2 * 4, "");
static_assert(sizeof(SherpaOnnxOnlineZipformer2CtcModelConfig) == 1 * 4, "");
static_assert(sizeof(SherpaOnnxOnlineModelConfig) ==
                  sizeof(SherpaOnnxOnlineTransducerModelConfig) +
                      sizeof(SherpaOnnxOnlineParaformerModelConfig) +
                      sizeof(SherpaOnnxOnlineZipformer2CtcModelConfig) + 9 * 4,
              "");
static_assert(sizeof(SherpaOnnxFeatureConfig) == 2 * 4, "");
static_assert(sizeof(SherpaOnnxKeywordSpotterConfig) ==
                  sizeof(SherpaOnnxFeatureConfig) +
                      sizeof(SherpaOnnxOnlineModelConfig) + 7 * 4,
              "");
static_assert(sizeof(SherpaOnnxSileroVadModelConfig) == 6 * 4, "");
static_assert(sizeof(SherpaOnnxTenVadModelConfig) == 6 * 4, "");
static_assert(sizeof(SherpaOnnxVadModelConfig) ==
                  sizeof(SherpaOnnxSileroVadModelConfig) + 4 * 4 +
                      sizeof(SherpaOnnxTenVadModelConfig),
              "");

void CopyHeap(const char *src, int32_t num_bytes, char *dst) {
  std::copy(src, src + num_bytes, dst);
}
}
EOF

em++ -O3 -msimd128 -std=c++17 -I.. -c culina_wasm_kws_vad_bridge.cc -o culina_wasm_kws_vad_bridge.o

EXPORTED_FUNCTIONS='["_malloc","_free","_CopyHeap","_SherpaOnnxCreateKeywordSpotter","_SherpaOnnxDestroyKeywordSpotter","_SherpaOnnxCreateKeywordStream","_SherpaOnnxDestroyOnlineStream","_SherpaOnnxOnlineStreamAcceptWaveform","_SherpaOnnxOnlineStreamInputFinished","_SherpaOnnxIsKeywordStreamReady","_SherpaOnnxDecodeKeywordStream","_SherpaOnnxGetKeywordResult","_SherpaOnnxDestroyKeywordResult","_SherpaOnnxResetKeywordStream","_SherpaOnnxCreateVoiceActivityDetector","_SherpaOnnxDestroyVoiceActivityDetector","_SherpaOnnxVoiceActivityDetectorAcceptWaveform","_SherpaOnnxVoiceActivityDetectorDetected","_SherpaOnnxVoiceActivityDetectorEmpty","_SherpaOnnxVoiceActivityDetectorFront","_SherpaOnnxVoiceActivityDetectorPop","_SherpaOnnxVoiceActivityDetectorClear","_SherpaOnnxVoiceActivityDetectorReset","_SherpaOnnxDestroySpeechSegment"]'

# Collect both sherpa-onnx static archives and fetched ONNX Runtime archives.
CORE_LIBS=$(find lib -name "*.a" | sort)
ORT_LIBS=$(find _deps -path "*/lib/*.a" 2>/dev/null | sort || true)

mkdir -p /tmp/culina-wasm-out
em++ -O3 -msimd128 \
  culina_wasm_kws_vad_bridge.o \
  -Wl,--start-group ${CORE_LIBS} ${ORT_LIBS} -Wl,--end-group \
  -sWASM=1 \
  -sMODULARIZE=1 \
  -sEXPORT_ES6=1 \
  -sEXPORT_NAME=createSherpaOnnxKwsVadModule \
  -sENVIRONMENT=worker,web \
  -sSTACK_SIZE=10485760 \
  -sALLOW_MEMORY_GROWTH=1 \
  -sINITIAL_MEMORY=33554432 \
  -sMAXIMUM_MEMORY=134217728 \
  -sFORCE_FILESYSTEM=1 \
  -sEXPORTED_RUNTIME_METHODS='["FS","HEAPF32","HEAPU8","UTF8ToString","stringToUTF8","lengthBytesUTF8","setValue","getValue"]' \
  -sEXPORTED_FUNCTIONS="${EXPORTED_FUNCTIONS}" \
  -o /tmp/culina-wasm-out/sherpa-onnx-kws-vad.js

# Wrap ABI-matched upstream KWS and VAD JS helpers in isolated IIFEs so:
# 1) freeConfig functions in the two files do not collide,
# 2) implicit `offset = 0` globals in sherpa-onnx-vad.js are properly scoped in ES6 strict mode,
# 3) multi-line CommonJS `if (typeof process ...)` exports are cleanly stripped.
python3 - <<'PY'
from pathlib import Path
import re

core_js = Path("/tmp/culina-wasm-out/sherpa-onnx-kws-vad.js").read_text(encoding="utf-8")
kws_js = Path("../wasm/kws/sherpa-onnx-kws.js").read_text(encoding="utf-8")
vad_js = Path("../wasm/vad/sherpa-onnx-vad.js").read_text(encoding="utf-8")

cjs_tail = re.compile(r"\nif\s*\(typeof\s+process\b[\s\S]*\Z")
kws_clean = cjs_tail.sub("\n", kws_js)
vad_clean = cjs_tail.sub("\n", vad_js)

bundle = (
    core_js
    + "\n// --- ABI-matched sherpa-onnx KWS helper (isolated scope) ---\n"
    + "const { createKws } = (() => {\n"
    + "  let offset = 0;\n"
    + kws_clean
    + "\n  return { createKws };\n"
    + "})();\n"
    + "\n// --- ABI-matched sherpa-onnx VAD helper (isolated scope) ---\n"
    + "const { createVad } = (() => {\n"
    + "  let offset = 0;\n"
    + vad_clean
    + "\n  return { createVad };\n"
    + "})();\n"
    + "\nexport { createKws, createVad };\n"
)

Path("/out/sherpa-onnx-kws-vad.js").write_text(bundle, encoding="utf-8")
PY

cp /tmp/culina-wasm-out/sherpa-onnx-kws-vad.wasm /out/sherpa-onnx-kws-vad.wasm
ls -lh /out/sherpa-onnx-kws-vad.js /out/sherpa-onnx-kws-vad.wasm
EOS

echo "[culina] Done. Run: node frontend/scripts/fetch-voice-models.mjs --out ${OUT_DIR} --manifest-only"
