#!/usr/bin/env bash
# Publishes the tested Linux build as a GitHub release, once per build.
#   release.sh DIR KEY     DIR: lds-chromium-<version>-linux-x64.tar.xz and SHA256SUMS; KEY: build-key.sh
# Environment: GH_TOKEN, GITHUB_REPOSITORY, GITHUB_SHA.
set -euo pipefail
DIR="${1:?directory of the package required}" KEY="${2:?build key required}"
[[ "$KEY" =~ ^[0-9a-f]{10}$ ]] || { echo "::error::release: invalid build key"; exit 2; }
cd "$DIR"
sha256sum -c SHA256SUMS
files=(lds-chromium-*-linux-x64.tar.xz)
file="${files[0]}"
[[ "${#files[@]}" -eq 1 && "$file" =~ ^lds-chromium-([0-9]+(\.[0-9]+){3})-linux-x64\.tar\.xz$ ]] || { echo "::error::release: unexpected package: ${files[*]}"; exit 1; }
version="${BASH_REMATCH[1]}" tag="chromium-${BASH_REMATCH[1]}-$KEY"
if gh release view "$tag" --repo "$GITHUB_REPOSITORY" > /dev/null 2>&1; then
  echo "::notice::release: $tag is already published"
  exit 0
fi
# a binary may be passed on only with the notices of what it contains
tar -tJf "$file" > ../contents.txt
for f in CREDITS.html LICENSE THIRD_PARTY_NOTICES.md; do
  grep -qxF "lds-chromium-$version/$f" ../contents.txt || { echo "::error::release: the package has no $f"; exit 1; }
done
cat > ../notes.md <<NOTES
LDS Chromium $version for Linux x86_64, tested on Ubuntu 24.04.

\`\`\`sh
sha256sum -c SHA256SUMS
sudo tar --no-same-owner -xJf $file -C /opt
\`\`\`

LDS finds the build by itself: Settings → Browser builds → Refresh. The rest of the setup is in [INSTALL.md](https://github.com/$GITHUB_REPOSITORY/blob/$GITHUB_SHA/docs/INSTALL.md).

Built from Chromium's official source and the [patches of this commit](https://github.com/$GITHUB_REPOSITORY/tree/$GITHUB_SHA/native/chromium). Licences: \`LICENSE\`, \`THIRD_PARTY_NOTICES.md\` and \`CREDITS.html\` in the archive. The build contains H.264, HEVC and AAC, which may need patent licences where you use or distribute it.
NOTES
gh release create "$tag" "$file" SHA256SUMS --repo "$GITHUB_REPOSITORY" --target "$GITHUB_SHA" \
  --title "LDS Chromium $version for Linux (x64)" --notes-file ../notes.md
echo "::notice::release: $tag"
