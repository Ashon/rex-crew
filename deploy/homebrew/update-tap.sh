#!/usr/bin/env bash
# Renders the tap's Formula/rex-crew.rb for a released tag: copies the template next to this
# script, fills in the tag's source tarball and its sha256, and fails if a placeholder survives or
# the url names another version. Ashon/homebrew-release's bin/release runs it; to run it by hand,
# use a checkout of the same tag so the template matches the release:
#   deploy/homebrew/update-tap.sh v0.3.0 path/to/homebrew-tap
set -euo pipefail

TAG="${1:?usage: update-tap.sh vX.Y.Z [tap-dir]}"
TAP_DIR="${2:-.}"
VERSION="${TAG#v}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
URL="https://github.com/Ashon/rex-crew/archive/refs/tags/${TAG}.tar.gz"
# ARCHIVE_URL overrides the tarball the sum is taken from and the formula points at (a local
# file:// copy when testing the script). A release never sets it.
SOURCE="${ARCHIVE_URL:-$URL}"

[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "not a vX.Y.Z tag: ${TAG}" >&2; exit 1; }

# The release has no sidecar sums: the source is GitHub's tarball of the tag, so the sum is taken
# from it. It is fetched before anything is written, so a missing tag leaves the tap untouched.
sum=$(curl -fsSL "$SOURCE" | shasum -a 256 | awk '{print $1}')
[[ "$sum" =~ ^[0-9a-f]{64}$ ]] && [ "$sum" != "$(printf '' | shasum -a 256 | awk '{print $1}')" ] ||
  { echo "no tarball for ${TAG} at ${SOURCE}" >&2; exit 1; }

FORMULA="${TAP_DIR}/Formula/rex-crew.rb"
mkdir -p "${TAP_DIR}/Formula"
# sed without -i writes to a new file, so BSD and GNU sed behave the same.
sed -e "s|^  url \".*\"$|  url \"${SOURCE}\"|" \
  -e "s/REPLACE_SHA256_TARBALL/${sum}/" \
  "${HERE}/Formula/rex-crew.rb" >"${FORMULA}"

if grep -n "REPLACE_" "$FORMULA"; then
  echo "a placeholder survived in ${FORMULA}" >&2
  exit 1
fi
grep -q "^  url \"${SOURCE}\"$" "$FORMULA" || {
  echo "the url line in ${FORMULA} is not ${SOURCE}" >&2
  exit 1
}
if [ -z "${ARCHIVE_URL:-}" ]; then
  grep -q "/${TAG}\.tar\.gz\"$" "$FORMULA" || {
    echo "the url in ${FORMULA} does not name ${TAG}" >&2
    exit 1
  }
fi
echo "tap updated to ${TAG}: ${FORMULA}"
