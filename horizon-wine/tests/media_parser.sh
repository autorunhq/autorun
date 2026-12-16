#!/bin/sh
# Host test of the movie parser (source/media_parser.c): FFmpeg from
# vendor/ffmpeg with what cmake/Media.cmake gives the runtime, and the encoders
# that write the test's files. FFmpeg is kept in build-media-test.
set -eu
root="$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)"
horizon_wine="$root/horizon-wine"
pe="${WINE_NX_PE_BUILD_DIR:-$horizon_wine/build-wine-amd64-pe}"
ffmpeg="${WINE_NX_FFMPEG_SOURCE:-$horizon_wine/vendor/ffmpeg}"
build="${WINE_NX_MEDIA_TEST_DIR:-$horizon_wine/build-media-test}"
[ -f "$pe/include/mfobjects.h" ] || { echo "no $pe/include/mfobjects.h: build Wine's headers first" >&2; exit 1; }
movies="$(sed -n '/^set(media_movies/,/)/p' "$horizon_wine/cmake/Media.cmake" | grep -o -- '--enable[^ )]*')"
mkdir -p "$build"
build="$(CDPATH= cd -- "$build" && pwd)"
if [ "$(cat "$build/movies" 2>/dev/null)" != "$movies" ]; then
    rm -rf "$build/ffmpeg"
    mkdir -p "$build/ffmpeg"
    # shellcheck disable=SC2086
    (cd "$build/ffmpeg" && "$ffmpeg/configure" --prefix="$build/install" --cc="${CC:-clang}" \
        --disable-everything --disable-autodetect --disable-programs --disable-doc --disable-network \
        --disable-avdevice --disable-avfilter --disable-postproc --enable-static --disable-shared \
        --enable-decoder=h264,aac,wmav1,wmav2,wmapro,wmalossless --enable-demuxer=mov \
        --enable-parser=h264,aac --enable-bsf=h264_mp4toannexb $movies --enable-protocol=file \
        --enable-muxer=avi,asf,mpeg1system,mpeg2vob,wav \
        --enable-encoder=cinepak,rawvideo,mpeg4,msmpeg4v3,wmv1,wmv2,mpeg1video,mpeg2video,mp2,wmav1,wmav2 \
        --enable-encoder=pcm_s16le,adpcm_ms,adpcm_ima_wav >"$build/configure.log" &&
        make -j"${WINE_NX_JOBS:-8}" install >"$build/make.log" 2>&1)
    printf '%s' "$movies" >"$build/movies"
fi
out="$(mktemp -d "${TMPDIR:-/tmp}/wine-nx-movies.XXXXXX")"
trap 'rm -rf "$out"' EXIT HUP INT TERM
# The parser's own code is checked; FFmpeg's arithmetic is its own.
"${CC:-clang}" -std=gnu11 -fms-extensions -Wall -Wno-unused-function -Wno-missing-braces -Wno-initializer-overrides \
    -Wno-deprecated-declarations -g -fsanitize="${WINE_NX_SANITIZE:-address,undefined}" -fno-omit-frame-pointer \
    -D__WINESRC__ -D_WIN64 -DWINE_UNIX_LIB -I"$pe/include" -I"$root/include" -I"$build/install/include" \
    "$horizon_wine/tests/media_parser.c" "$horizon_wine/source/media_parser.c" \
    -L"$build/install/lib" -lavformat -lavcodec -lswscale -lswresample -lavutil -lm -lpthread -o "$out/media_parser"
"$out/media_parser" "$out"
