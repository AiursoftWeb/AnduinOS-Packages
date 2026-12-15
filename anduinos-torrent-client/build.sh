#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
source "$SCRIPT_DIR/../lib/build-guards.sh"

ARCH=$1
if [ -z "$ARCH" ]; then
    ARCH="amd64"
fi

need_cmd python3
need_cmd msgfmt gettext
need_cmd blueprint-compiler
need_cmd glib-compile-resources libglib2.0-dev-bin
need_cmd glib-compile-schemas libglib2.0-dev-bin
need_cmd cargo

echo "Compiling locales..."
bash "$SCRIPT_DIR/compile-locales.sh"

echo "Building anduinos-torrent-client for architecture: $ARCH"

mkdir -p obj

if [ "$ARCH" == "arm64" ]; then
    need_cmd aarch64-linux-gnu-gcc gcc-aarch64-linux-gnu
    need_cmd aarch64-linux-gnu-g++ g++-aarch64-linux-gnu

    export PKG_CONFIG_ALLOW_CROSS=1
    export PKG_CONFIG_PATH=""
    export PKG_CONFIG_LIBDIR=/usr/lib/aarch64-linux-gnu/pkgconfig:/usr/share/pkgconfig

    if ! pkg-config --exists libtorrent-rasterbar; then
        echo "BUILD ERROR: libtorrent-rasterbar-dev:arm64 is required for arm64 builds. Install with: sudo apt install -y libtorrent-rasterbar-dev:arm64" >&2
        exit 1
    fi

    export CC_aarch64_unknown_linux_gnu=aarch64-linux-gnu-gcc
    export CXX_aarch64_unknown_linux_gnu=aarch64-linux-gnu-g++
    export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER=aarch64-linux-gnu-gcc

    # Use lld so --gc-sections runs before --as-needed; GNU ld.bfd otherwise keeps a
    # dead DT_NEEDED entry on libcrypto.so.3 from Boost.Asio's unused inline ssl_category,
    # which breaks startup on suites shipping OpenSSL 4 (libssl4 / libcrypto.so.4).
    RUSTC_HOST="$(rustc -vV | sed -n 's/^host: //p')"
    RUST_GCC_LD="$(rustc --print sysroot)/lib/rustlib/${RUSTC_HOST}/bin/gcc-ld"
    if [ -x "$RUST_GCC_LD/ld.lld" ]; then
        export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS="${CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS:+$CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS }-C link-arg=-B${RUST_GCC_LD} -C link-arg=-fuse-ld=lld"
    elif command -v ld.lld >/dev/null 2>&1; then
        export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS="${CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS:+$CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS }-C link-arg=-fuse-ld=lld"
    fi

    cargo build --locked --release --target aarch64-unknown-linux-gnu
    cp target/aarch64-unknown-linux-gnu/release/anduinos-torrent-client obj/anduinos-torrent-client
    NOTICE_TARGET=aarch64-unknown-linux-gnu
else
    need_cmd g++

    if ! pkg-config --exists libtorrent-rasterbar; then
        echo "BUILD ERROR: libtorrent-rasterbar-dev is required. Install with: sudo apt install -y libtorrent-rasterbar-dev" >&2
        exit 1
    fi

    cargo build --locked --release
    cp target/release/anduinos-torrent-client obj/anduinos-torrent-client
    NOTICE_TARGET="$(rustc -vV | sed -n 's/^host: //p')"
fi

# Keep upstream crate and Rust standard-library attribution with the executable.
python3 "$SCRIPT_DIR/../lib/rust-notices.py" "$NOTICE_TARGET" obj/RUST-THIRD-PARTY-NOTICES.gz
