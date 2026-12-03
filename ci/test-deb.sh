#!/bin/bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

suite=${1:?Debian suite required}
arch=${2:?Debian architecture required}
directory=$(realpath "${3:?artifact directory required}")
fixtures=$(realpath "${4:?test fixtures required}")
. /etc/os-release
test "$ID" = debian
test "$VERSION_CODENAME" = "$suite"
test "$(dpkg --print-architecture)" = "$arch"

shopt -s nullglob
packages=("$directory"/noaa-apt_*_"$arch".deb)
test "${#packages[@]}" -eq 1
runtime=${packages[0]}
test "$(dpkg-deb -f "$runtime" Package)" = noaa-apt
test "$(dpkg-deb -f "$runtime" Architecture)" = "$arch"
version=$(dpkg-deb -f "$runtime" Version)

apt-get update
apt-get install -y --no-install-recommends "$runtime"
test "$(dpkg-query -W -f='${Version}' noaa-apt)" = "$version"
test -x /usr/bin/noaa-apt
test -s /usr/share/man/man1/noaa-apt.1.gz
test -s /usr/share/applications/ar.com.mbernardi.noaa-apt.desktop
test -s /usr/share/noaa-apt/icon.png
test -s /usr/share/noaa-apt/palettes/noaa-apt-daylight.png
test -s /usr/share/noaa-apt/shapefiles/countries.shp

# Use an unrelated working directory and a local TLE to exercise packaged map
# resources without relying on a desktop session or a satellite-data service.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
ldd /usr/bin/noaa-apt > shared-libraries
grep -F libgtk-3.so shared-libraries
if grep -F 'not found' shared-libraries; then
    exit 1
fi
timeout 180 noaa-apt -q "$fixtures/test_11025hz.wav" --tle "$fixtures/test_tle.txt" \
    -s noaa_19 -R auto -m yes -t 2018-12-22T20:39:41-00:00 -o decoded.png > decode.log
grep -Fx "noaa-apt image decoder version ${version%-*}" decode.log
test "$(stat -c %s decoded.png)" -gt 1024
printf '\211PNG\r\n\032\n' | cmp -n 8 - decoded.png

if [[ "$arch" = amd64 ]]; then
    source_package="$directory/noaa-apt-src_${version}_all.deb"
    apt-get install -y --no-install-recommends dpkg-dev "$source_package"
    test "$(dpkg-query -W -f='${Architecture} ${Version}' noaa-apt-src)" = "all $version"
    source_dir=/usr/src/noaa-apt
    for file in "noaa-apt_$version.dsc" "noaa-apt_$version.debian.tar.xz" "noaa-apt_${version%-*}.orig.tar.gz"; do
        cmp "$source_dir/$file" "$directory/$file"
    done
    dpkg-source --require-strong-checksums -x "$source_dir/noaa-apt_$version.dsc" "$work/source"
    test -s "$work/source/Cargo.lock"
    test -s "$work/source/src/main.rs"
    test "$(dpkg-parsechangelog -l "$work/source/debian/changelog" -S Version)" = "$version"
fi
