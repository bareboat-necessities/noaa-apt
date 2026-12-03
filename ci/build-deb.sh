#!/bin/bash
set -euo pipefail

suite=${1:?Debian suite required}
arch=${2:?Debian architecture required}
export SOURCE_DATE_EPOCH=${3:?source commit timestamp required}
archive=${4:?source archive required}
output=${5:?artifact directory required}
export DEBIAN_FRONTEND=noninteractive
export DEB_BUILD_OPTIONS="${DEB_BUILD_OPTIONS:+$DEB_BUILD_OPTIONS }noautodbgsym"
export CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-3}

case "$suite" in
    bookworm) revision=deb12u1 ;;
    trixie) revision=deb13u1 ;;
    *) echo "Unsupported Debian suite: $suite" >&2; exit 1 ;;
esac
case "$arch" in
    amd64|arm64|armhf) ;;
    *) echo "Unsupported Debian architecture: $arch" >&2; exit 1 ;;
esac
. /etc/os-release
test "$ID" = debian
test "$VERSION_CODENAME" = "$suite"
[[ "$SOURCE_DATE_EPOCH" =~ ^[0-9]+$ ]]

build_arch=$(dpkg --print-architecture)
if [[ "$build_arch" != "$arch" ]]; then
    test "$build_arch:$arch" = amd64:armhf
    dpkg --add-architecture "$arch"
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/source"
tar -xf "$archive" -C "$work/source"
mkdir -p "$output"
output=$(realpath "$output")

apt-get update
apt-get install -y --no-install-recommends build-essential dpkg-dev
base_version=$(dpkg-parsechangelog -l "$work/source/debian/changelog" -S Version)
upstream_version=${base_version%-*}
directory="noaa-apt-$upstream_version"
mv "$work/source" "$work/$directory"
cd "$work/$directory"
apt-get build-dep -y --no-install-recommends --host-architecture "$arch" .

if [[ "$build_arch" != "$arch" ]]; then
    # Both Debian suites may select cargo-web. Use the standard library built
    # with the exact native compiler selected by APT.
    rust_target_std=libstd-rust-dev
    if [[ $(dpkg-query -W -f='${db:Status-Status}' "libstd-rust-web-dev:$build_arch" 2>/dev/null || true) == installed ]]; then
        rust_target_std=libstd-rust-web-dev
    fi
    rust_target_version=$(dpkg-query -W -f='${Version}' "$rust_target_std:$build_arch")
    apt-get install -y --no-install-recommends gcc-arm-linux-gnueabihf \
        libc6-dev-armhf-cross "$rust_target_std:$arch=$rust_target_version"
    export CARGO_BUILD_TARGET=armv7-unknown-linux-gnueabihf
    export CARGO_TARGET_ARMV7_UNKNOWN_LINUX_GNUEABIHF_LINKER=arm-linux-gnueabihf-gcc
    export CC_armv7_unknown_linux_gnueabihf=arm-linux-gnueabihf-gcc
    export PKG_CONFIG_ALLOW_CROSS=1
    export PKG_CONFIG_LIBDIR_armv7_unknown_linux_gnueabihf=/usr/lib/arm-linux-gnueabihf/pkgconfig:/usr/share/pkgconfig
    # The host's ARMv7 binfmt handler runs the cross-built Cargo test binary.
    test -d "$(rustc --print target-libdir --target "$CARGO_BUILD_TARGET")"
fi

maintainer=$(dpkg-parsechangelog -S Maintainer)
stamp=$(date -u -d "@$SOURCE_DATE_EPOCH" +%Y%m%d%H%M)
build_date=$(LC_ALL=C date -u -R -d "@$SOURCE_DATE_EPOCH")
version="$base_version+$revision+$stamp"
dpkg --validate-version "$version"
dpkg --compare-versions "$version" gt 1.4.1-2

{
    printf 'noaa-apt (%s) %s; urgency=medium\n\n' "$version" "$suite"
    printf '  * Build Debian packages from this source commit.\n\n'
    printf ' -- %s  %s\n\n' "$maintainer" "$build_date"
    cat debian/changelog
} > debian/changelog.release
mv debian/changelog.release debian/changelog

# The orig tarball is identical for both suites. Only Debian packaging is suite-specific.
if [[ "$arch" = amd64 ]]; then
    orig="$work/noaa-apt_$upstream_version.orig.tar.gz"
    LC_ALL=C tar --sort=name --mtime="@$SOURCE_DATE_EPOCH" --format=gnu \
        --owner=0 --group=0 --numeric-owner --exclude="$directory/debian" \
        -cf - -C "$work" "$directory" | gzip -n > "$orig"
    (cd "$work" && dpkg-source -b "$directory")
    source_files=("$work/noaa-apt_$version.dsc" "$orig" "$work/noaa-apt_$version.debian.tar.xz")
    package="$work/source-package"
    install -d "$package/DEBIAN" "$package/usr/src/noaa-apt" "$package/usr/share/doc/noaa-apt-src"
    install -m 0644 "${source_files[@]}" "$package/usr/src/noaa-apt/"
    install -m 0644 debian/copyright "$package/usr/share/doc/noaa-apt-src/"
    gzip -n -9 < debian/changelog > "$package/usr/share/doc/noaa-apt-src/changelog.gz"
    installed_size=$(du --apparent-size -sk "$package/usr" | cut -f 1)
    cat > "$package/DEBIAN/control" <<EOF
Package: noaa-apt-src
Source: noaa-apt
Version: $version
Architecture: all
Section: devel
Priority: optional
Installed-Size: $installed_size
Maintainer: $maintainer
Homepage: https://github.com/bareboat-necessities/noaa-apt
Description: Debian source files for NOAA APT
 This package installs the source description and archives under
 /usr/src/noaa-apt/ for extraction with dpkg-source.
EOF
    (cd "$package" && find usr -type f -print0 | sort -z | xargs -0 md5sum > DEBIAN/md5sums)
    dpkg-deb --root-owner-group --build "$package" "$output/noaa-apt-src_${version}_all.deb"
    install -m 0644 "${source_files[@]}" "$output/"
fi

dpkg-buildpackage --host-arch "$arch" --build=binary --no-sign
stem="$work/noaa-apt_${version}_$arch"
install -m 0644 "$stem.deb" "$stem.buildinfo" "$stem.changes" "$output/"
