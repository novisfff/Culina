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

docker run --rm \
  -v "${ABS_BUILD_DIR}:/build" \
  -v "${ABS_OUT_DIR}:/out" \
  -e "SHERPA_ONNX_VERSION=${SHERPA_ONNX_VERSION}" \
  "${EMSDK_IMAGE}" \
  bash -euo pipefail -c '
    cd /build
    if [ ! -d sherpa-onnx/.git ]; then
      git clone --depth 1 --branch "${SHERPA_ONNX_VERSION}" https://github.com/k2-fsa/sherpa-onnx.git
    fi
    cd sherpa-onnx
    mkdir -p build-wasm-kws-vad
    cd build-wasm-kws-vad

    # Single-threaded SIMD build: no USE_PTHREADS, no SharedArrayBuffer,
    # dynamic FS injection for models & keywords.txt (no --preload-file .data).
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
      -DSHERPA_ONNX_ENABLE_WASM=ON \
      -DSHERPA_ONNX_ENABLE_WASM_KWS=ON \
      -DSHERPA_ONNX_ENABLE_WASM_VAD=ON \
      -DSHERPA_ONNX_ENABLE_BINARY=OFF \
      -DCMAKE_C_FLAGS="-O3 -msimd128" \
      -DCMAKE_CXX_FLAGS="-O3 -msimd128" \
      ..

    cmake --build . --target sherpa-onnx-c-api -j "$(nproc)"

    # Link a single modularized ES6 Web Worker module exporting FS + C API functions.
    EXPORTED_FUNCTIONS='\''["_malloc","_free","_SherpaOnnxCreateKeywordSpotter","_SherpaOnnxDestroyKeywordSpotter","_SherpaOnnxCreateKeywordStream","_SherpaOnnxDestroyKeywordStream","_SherpaOnnxAcceptWaveform","_SherpaOnnxIsKeywordStreamReady","_SherpaOnnxDecodeKeywordStream","_SherpaOnnxGetKeywordResult","_SherpaOnnxDestroyKeywordResult","_SherpaOnnxResetKeywordStream","_SherpaOnnxCreateVoiceActivityDetector","_SherpaOnnxDestroyVoiceActivityDetector","_SherpaOnnxVoiceActivityDetectorAcceptWaveform","_SherpaOnnxVoiceActivityDetectorDetected","_SherpaOnnxVoiceActivityDetectorEmpty","_SherpaOnnxVoiceActivityDetectorFront","_SherpaOnnxVoiceActivityDetectorPop","_SherpaOnnxVoiceActivityDetectorClear","_SherpaOnnxVoiceActivityDetectorReset","_SherpaOnnxDestroySpeechSegment"]'\''

    LIB_FILES=$(find lib -name "*.a" | tr "\n" " ")
    em++ -O3 -msimd128 \
      -Wl,--whole-archive ${LIB_FILES} -Wl,--no-whole-archive \
      -sWASM=1 \
      -sMODULARIZE=1 \
      -sEXPORT_ES6=1 \
      -sEXPORT_NAME=createSherpaOnnxKwsVadModule \
      -sENVIRONMENT=worker,web \
      -sALLOW_MEMORY_GROWTH=1 \
      -sINITIAL_MEMORY=33554432 \
      -sMAXIMUM_MEMORY=134217728 \
      -sFORCE_FILESYSTEM=1 \
      -sEXPORTED_RUNTIME_METHODS='\''["FS","HEAPF32","HEAPU8","UTF8ToString","stringToUTF8","lengthBytesUTF8","setValue","getValue"]'\'' \
      -sEXPORTED_FUNCTIONS="${EXPORTED_FUNCTIONS}" \
      -o /out/sherpa-onnx-kws-vad.core.js

    # Bundle ABI-matched upstream KWS and VAD JS helpers from the exact sherpa-onnx checkout
    # alongside the ES6 factory so struct offsets never drift across versions.
    cp ../wasm/kws/sherpa-onnx-kws.js /out/sherpa-onnx-kws.helper.js
    cp ../wasm/vad/sherpa-onnx-vad.js /out/sherpa-onnx-vad.helper.js
    cat /out/sherpa-onnx-kws-vad.core.js > /out/sherpa-onnx-kws-vad.js
    {
      echo ""
      echo "// --- ABI-matched sherpa-onnx KWS & VAD helpers (${SHERPA_ONNX_VERSION}) ---"
      sed -e "s/^if (typeof process.*\$/if (false) {/" /out/sherpa-onnx-kws.helper.js
      echo ""
      sed -e "s/^if (typeof process.*\$/if (false) {/" /out/sherpa-onnx-vad.helper.js
      echo ""
      echo "export { createKws, createVad };"
    } >> /out/sherpa-onnx-kws-vad.js
    rm -f /out/sherpa-onnx-kws-vad.core.js /out/sherpa-onnx-kws.helper.js /out/sherpa-onnx-vad.helper.js

    ls -lh /out/sherpa-onnx-kws-vad.js /out/sherpa-onnx-kws-vad.wasm
  '

echo "[culina] Done. Run: node frontend/scripts/fetch-voice-models.mjs --out ${OUT_DIR} --manifest-only"
