#!/usr/bin/env bash
# One stage of the Linux Chromium build on a GitHub-hosted runner, where a job ends after 6 hours and the build takes
# longer on 4 cores. The stage restores the build tree the previous stage saved (if any), runs native/chromium/build.sh
# for what is left of its time budget and then either saves the tree for the next stage (status=running) or, when the
# build finished, its unit tests passed and it was installed, packs the installed build (status=completed).
#   chromium-stage.sh STAGE FINAL     FINAL=true: the last stage fails instead of handing on.
# Environment: LDS_STAGE_BUDGET (seconds of build per stage, default 5 h 10 min from the job's start), GITHUB_OUTPUT.
set -euo pipefail
STAGE="$1" FINAL="${2:-false}"
JOB_START="${LDS_JOB_START:-$(date +%s)}"
BUDGET="${LDS_STAGE_BUDGET:-18600}"
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
source "$REPO/native/chromium/VERSION"
note() { echo "::notice::stage $STAGE: $*"; }

# The work tree goes to the filesystem with the most free space, the saved tree to the other one when it has room.
free_kb() { df -Pk "$1" 2>/dev/null | awk 'NR==2 {print $4}'; }
root_kb=$(free_kb /) mnt_kb=$(free_kb /mnt || echo 0)
if [ "${mnt_kb:-0}" -gt "$root_kb" ]; then BIG=/mnt; SMALL=/; else BIG=/; SMALL=/mnt; fi
WORK="$BIG/lds-work"
sudo mkdir -p "$WORK" && sudo chown "$(id -u):$(id -g)" "$WORK"
STATE_DIR="${LDS_STATE_DIR:?}"
mkdir -p "$STATE_DIR"
DEST="$RUNNER_TEMP/pkg/lds-chromium-$CHROMIUM_VERSION"
df -h / /mnt 2>/dev/null || true

if [ -f "$STATE_DIR/tree.tar.zst" ]; then
  note "restoring the build tree of the previous stage ($(du -h "$STATE_DIR/tree.tar.zst" | cut -f1))"
  zstd -d -c "$STATE_DIR/tree.tar.zst" | tar -xf - -C "$WORK"
  rm -f "$STATE_DIR/tree.tar.zst"
fi

left=$(( JOB_START + BUDGET - $(date +%s) ))
[ "$left" -gt 600 ] || { echo "::error::stage $STAGE: no time left to build ($left s)"; exit 1; }
note "building for at most $((left / 60)) min"
set +e
LDS_PREFLIGHT=warn LDS_BUILD_PINNED=1 LDS_CHROMIUM_STAGE=install LDS_BUILD_LOCK="$RUNNER_TEMP/lds-chromium-build.lock" \
  timeout -k 10m -s INT "$left" "$REPO/native/chromium/build.sh" "$WORK" "$DEST" 2>&1 | tee "$RUNNER_TEMP/build.log"
rc=${PIPESTATUS[0]}
set -e
# the tarball is needed only to extract the sources, which the saved tree carries
rm -f "$WORK/$TARBALL"
df -h / /mnt 2>/dev/null || true

if [ "$rc" -eq 0 ] && [ -x "$DEST/chrome" ] && [ -f "$DEST/lds-build.json" ]; then
  tar -C "$RUNNER_TEMP/pkg" -cf - "lds-chromium-$CHROMIUM_VERSION" | xz -T0 -6 > "$RUNNER_TEMP/pkg/lds-chromium-$CHROMIUM_VERSION-linux-x64.tar.xz"
  (cd "$RUNNER_TEMP/pkg" && sha256sum "lds-chromium-$CHROMIUM_VERSION-linux-x64.tar.xz" > SHA256SUMS && cat SHA256SUMS)
  note "build complete: $(cat "$RUNNER_TEMP/pkg/SHA256SUMS")"
  echo "status=completed" >> "$GITHUB_OUTPUT"
  exit 0
fi
if [ "$rc" -eq 124 ] && [ "$FINAL" != true ]; then
  # Ninja stopped on SIGINT with its log and deps saved: the next stage goes on from here.
  last=$(grep -o '^\[[0-9]*/[0-9]*\]' "$RUNNER_TEMP/build.log" | tail -n 1 || true)
  note "time budget used up at ninja step $last; saving the build tree"
  # the archive goes to the other filesystem when it has room for it (about a third of the tree)
  need_kb=$(( $(du -sk "$WORK" | cut -f1) / 2 ))
  if [ "$(free_kb "$SMALL" || echo 0)" -gt "$need_kb" ]; then SAVE="$SMALL/lds-state"; else SAVE="$BIG/lds-state"; fi
  sudo mkdir -p "$SAVE" && sudo chown "$(id -u):$(id -g)" "$SAVE"
  tar -C "$WORK" -cf - . | zstd -T0 -3 -q -o "$SAVE/tree.tar.zst"
  ls -la "$SAVE"
  echo "state=$SAVE/tree.tar.zst" >> "$GITHUB_OUTPUT"
  echo "status=running" >> "$GITHUB_OUTPUT"
  exit 0
fi
echo "::error::stage $STAGE: build.sh exited with $rc"
tail -n 40 "$RUNNER_TEMP/build.log" | sed 's/^/::error::/' || true
exit 1
