#!/bin/sh
# Installs onlyhere: one file that needs Python 3.9+ and git, nothing else.
#
#   curl -fsSL https://raw.githubusercontent.com/bartlomiejBabij-dev/onlyhere/main/install.sh | sh
#
# Settings, as environment variables:
#   ONLYHERE_INSTALL_DIR   where to put it (default: ~/.local/bin)
#   ONLYHERE_VERSION       a release tag like v0.1.0 (default: the latest release)
#
# To uninstall, delete the file.

set -eu

releases="https://github.com/bartlomiejBabij-dev/onlyhere/releases"

fail() {
    echo "onlyhere: $1" >&2
    exit 1
}

download() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL "$1" -o "$2"
    elif command -v wget >/dev/null 2>&1; then
        wget -q "$1" -O "$2"
    else
        fail "this script needs curl or wget"
    fi
}

# Everything is in a function, so a download that stops halfway runs nothing.
main() {
    command -v git >/dev/null 2>&1 || fail "git is not installed"
    command -v python3 >/dev/null 2>&1 || fail "python3 is not installed, and onlyhere needs Python 3.9 or newer"
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' ||
        fail "this is $(python3 -V 2>&1), and onlyhere needs Python 3.9 or newer"

    directory="${ONLYHERE_INSTALL_DIR:-$HOME/.local/bin}"
    if [ -n "${ONLYHERE_VERSION:-}" ]; then
        url="$releases/download/$ONLYHERE_VERSION/onlyhere.pyz"
    else
        url="$releases/latest/download/onlyhere.pyz"
    fi

    mkdir -p "$directory"
    new="$directory/.onlyhere.$$"
    trap 'rm -f "$new"' EXIT
    download "$url" "$new" || fail "could not download $url"
    version="$(python3 "$new" --version 2>/dev/null)" || fail "the downloaded file does not run: $url"
    chmod 755 "$new"
    mv "$new" "$directory/onlyhere"

    echo "Installed $version to $directory/onlyhere"
    case ":$PATH:" in
        *":$directory:"*) echo "Try it: onlyhere demo" ;;
        *)
            echo "This directory is not in your PATH yet. Add this line to your shell profile:"
            echo "  export PATH=\"$directory:\$PATH\""
            ;;
    esac
}

main
