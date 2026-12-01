#!/usr/bin/env bash
# build-ark-toolchain.sh — Reproducible standalone builder for ArkCompiler Linux x64 oracle tools.
#
# Run once per new OpenHarmony release tag (e.g. OpenHarmony-v8.0-Release) on an ephemeral
# 16-core Ubuntu 22.04 cloud VM (~60 GB free disk), then upload the resulting ~45 MB archive
# to `erek-rs/erek-oracles` GitHub Releases (`toolchain-ohos-<ver>`).
#
# Usage:
#   ./scripts/build-ark-toolchain.sh OpenHarmony-7.0-Release /work/ohos-standalone
set -euo pipefail

TAG="${1:?usage: build-ark-toolchain.sh <OpenHarmony-Release-Tag> [workdir]}"
WORKDIR="${2:-$PWD/ohos-build-${TAG}}"
OUT_TAR="${PWD}/ark-toolchain-${TAG}-linux-x64.tar.zst"

mkdir -p "${WORKDIR}"
cd "${WORKDIR}"

if [ ! -f repo ]; then
  curl -fsSL https://gitee.com/oschina/repo/raw/fork_flow/repo-py3 -o repo
  chmod +x repo
fi

./repo init -u https://gitee.com/ark_standalone_build/manifest.git -b "${TAG}" --depth=1
./repo sync -c -j8 --force-sync
bash prebuilts_download.sh
python3 ark.py x64.release es2panda ark_disasm ark_js_vm -j"$(nproc)"

STAGE="$(mktemp -d)"
trap 'rm -rf "${STAGE}"' EXIT
mkdir -p "${STAGE}/bin" "${STAGE}/lib" "${STAGE}/licenses/third_party"

cp -Lf out/x64.release/arkcompiler/ets_frontend/es2abc "${STAGE}/bin/es2abc"
cp -Lf out/x64.release/arkcompiler/runtime_core/ark_disasm "${STAGE}/bin/ark_disasm"
cp -Lf out/x64.release/arkcompiler/ets_runtime/ark_js_vm "${STAGE}/bin/ark_js_vm"
cp -Lf out/x64.release/arkcompiler/ets_runtime/libark_jsruntime.so "${STAGE}/lib/libark_jsruntime.so"
chmod 755 "${STAGE}/bin/"* "${STAGE}/lib/"*

if [ -d third_party ]; then
  while IFS= read -r -d '' lic; do
    rel="${lic#third_party/}"
    mkdir -p "${STAGE}/licenses/third_party/$(dirname "${rel}")"
    cp -Lf "${lic}" "${STAGE}/licenses/third_party/${rel}"
  done < <(find third_party -type f \( -iname 'LICENSE*' -o -iname 'LICENCE*' -o -iname 'NOTICE*' -o -iname 'COPYING*' -o -iname 'COPYRIGHT*' \) -print0)
fi

tar --zstd -C "${STAGE}" -cf "${OUT_TAR}" bin lib licenses
sha256sum "${OUT_TAR}" | tee "${OUT_TAR}.sha256"
echo "==> Built toolchain archive: ${OUT_TAR}"
