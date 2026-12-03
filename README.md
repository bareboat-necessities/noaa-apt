# noaa-apt

NOAA APT image decoder. Runs on GNU/Linux, Windows, Raspberry Pi 2+, OSX and
Android+Termux.

Pull requests welcome, see [things to do on the development page](https://noaa-apt.mbernardi.com.ar/development.html#things-to-do).

## Downloads and instructions

[Visit the website](http://noaa-apt.mbernardi.com.ar/).

## Debian packages

[GitHub Releases](https://github.com/bareboat-necessities/noaa-apt/releases)
provides `noaa-apt` packages for Debian Bookworm and Trixie on amd64, arm64,
and armhf. Each suite also has a `noaa-apt-src` package containing the Debian
source files under `/usr/src/noaa-apt/`.

After configuring the [EmbarcOS APT repository](https://github.com/EmbarcOS/embarcos-repo-deb/blob/main/docs/debian-apt-setup.md)
for your Debian release, install the decoder with `sudo apt install noaa-apt`.

## About docker

Those docker images you are seeing are the environments I use to build
cross-platform binaries. Don't be afraid, you don't need docker for building for
yourself. Also you can use the pre built binaries.
