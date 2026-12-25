#!/usr/bin/env bash
# Prints a key of everything the packed Linux build is made from: a commit with the same key needs no new build
# (chromium-linux.yml takes the package from the cache), and a release is named by it.
set -euo pipefail
cd "$(dirname "$0")/../.."
git ls-files -s -- native/chromium native/ninja.sh native/preflight.py .github/scripts/chromium-stage.sh .github/actions/chromium-stage \
  | grep -v -E '\.md$|	native/chromium/(win|mac|tests)/' | sha256sum | cut -c1-10
