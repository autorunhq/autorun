#!/bin/sh
# The x86 runtime Autorun ships: 32-bit programs through WoW64 and the Box64
# dynarec, linked with mesa-switch (OpenGL through nvc0, Vulkan through NVK),
# into build-switch-wow64-mesa-switch, in the switch-dev image (switch-dev.txt).
# Build the AMD64 runtime first: build-amd64-components.sh configures the Wine
# tree whose headers both runtimes compile against.
set -eu
root="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
pe="$root/horizon-wine/build-wine-amd64-pe"
export PATH="${WINE_NX_LLVM_MINGW:-$root/horizon-wine/toolchains/llvm-mingw-20260505-ucrt-macos-universal}/bin:/opt/homebrew/opt/bison/bin:$PATH"
if [ ! -f "$pe/Makefile" ]; then
    echo "No Wine tree in build-wine-amd64-pe; build-amd64-components.sh configures it." >&2
    exit 1
fi
# The headers the runtime compiles against. The Windows modules it runs are the
# DLL repository's (horizon-dlls/tools/build-dlls.py); none are built here.
make -C "$pe" -j8 include/all
sh "$root/horizon-wine/tools/bootstrap-box64-core.sh"
sh "$root/horizon-wine/tools/bootstrap-wma.sh"
# The checkout belongs to the host user, not to the container's root, and
# git refuses to read such a repository. Box64Core.cmake reads vendor/box64,
# and CMakeLists.txt the checkout, for the tag and date the runtime was built
# from: without the date it never offers an update.
docker run --rm -v "$root:/work" -w /work -e NX_MESA="${WINE_NX_MESA_SWITCH_DIR:-}" \
    -e GIT_CONFIG_COUNT=2 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/work \
    -e GIT_CONFIG_KEY_1=safe.directory -e GIT_CONFIG_VALUE_1=/work/horizon-wine/vendor/box64 \
    "${WINE_NX_DEVKIT_IMAGE:-$(cat "$root/horizon-wine/switch-dev.txt")}" sh -ec '
    cmake -S horizon-wine -B horizon-wine/build-switch-wow64-mesa-switch -G Ninja \
        -DCMAKE_TOOLCHAIN_FILE=/work/horizon-wine/cmake/switch-devkitA64.cmake \
        -DWINE_NX_PE_BUILD_DIR=/work/horizon-wine/build-wine-amd64-pe \
        -DWINE_NX_BOX64_DYNAREC=ON -DWINE_NX_USB_STORAGE=ON -DCMAKE_BUILD_TYPE=Release \
        ${NX_MESA:+-DWINE_NX_MESA_SWITCH_DIR="$NX_MESA"}
    cmake --build horizon-wine/build-switch-wow64-mesa-switch --target wine-nx-runtime-nro -j 8
    '
