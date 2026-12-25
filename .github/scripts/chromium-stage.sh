#!/usr/bin/env bash
# One stage of the Linux Chromium build on a GitHub-hosted runner, where a job ends after 6 hours and the build takes
# longer on 4 cores. The stage restores the build tree the previous stage saved (if any), runs native/chromium/build.sh
# for what is left of its time budget and then either saves the tree for the next stage (status=running) or, when the
# build finished, its unit tests passed and it was installed, packs the installed build (status=completed).
#   chromium-stage.sh STAGE FINAL     FINAL=true: the last stage fails instead of handing on.
# Environment: LDS_STAGE_BUDGET (seconds of build per stage, default 5 h 10 min from the job's start), GITHUB_OUTPUT.
set -euo pipefail
STAGE="${1:?stage number required}" FINAL="${2:-false}"
[[ "$STAGE" =~ ^[1-9][0-9]*$ ]] || { echo "::error::invalid stage: $STAGE"; exit 2; }
[[ "$FINAL" == true || "$FINAL" == false ]] || { echo "::error::invalid final flag: $FINAL"; exit 2; }
JOB_START="${LDS_JOB_START:-$(date +%s)}"
BUDGET="${LDS_STAGE_BUDGET:-18600}"
MIN_LEFT="${LDS_STAGE_MIN_LEFT:-600}"
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
source "$REPO/native/chromium/VERSION"
note() { echo "::notice::stage $STAGE: $*"; }
# A failed build's cause as annotations, which a reader without access to the job's log still sees (a step shows at
# most 10): Ninja's first failed steps with their output, then the disks, the memory and any kernel OOM kill. Each is
# one annotation, its lines joined with %0A (workflow command escaping).
annotate() { sed -e 's/%/%25/g' -e 's/\r/%0D/g' | awk -v h="$1" 'BEGIN {printf "::error::%s", h} {printf "%%0A%s", $0} END {print ""}'; }
fail_report() {
  local log="$RUNNER_TEMP/build.log"
  if grep -q '^FAILED: ' "$log" 2>/dev/null; then
    grep -m 3 -A 30 '^FAILED: ' "$log" | head -n 90 | annotate "stage $STAGE: first failed Ninja steps" || true
  else
    tail -n 40 "$log" 2>/dev/null | annotate "stage $STAGE: end of the build log" || true
  fi
  { df -h / /mnt 2>/dev/null; free -m; sudo dmesg 2>/dev/null | grep -i -E 'out of memory|oom-kill|killed process' | tail -n 5; } \
    | annotate "stage $STAGE: disks, memory and OOM kills" || true
}

# The work tree is always mounted at /lds-work so build.ninja and .ninja_deps keep the same canonical paths across
# single-disk (/) and dual-disk (/mnt) runners; storage lives on the filesystem with the most free space.
free_kb() { { df -Pk "$1" 2>/dev/null || true; } | awk 'NR==2 {print $4; ok=1} END {if (!ok) print 0}'; }
root_kb=$(free_kb /) mnt_kb=$(free_kb /mnt)
if [ "$mnt_kb" -gt "$root_kb" ]; then BIG=/mnt; SMALL=/; else BIG=/; SMALL=/mnt; fi
if [ -n "${LDS_WORK_DIR:-}" ]; then
  WORK="$LDS_WORK_DIR"
  mkdir -p "$WORK"
else
  WORK="/lds-work"
  if [ "$BIG" != "/" ]; then
    sudo mkdir -p "$BIG/lds-work-data" "$WORK"
    mountpoint -q "$WORK" 2>/dev/null || sudo mount --bind "$BIG/lds-work-data" "$WORK"
  else
    sudo mkdir -p "$WORK"
  fi
  sudo chown "$(id -u):$(id -g)" "$WORK"
fi
SRC="$WORK/chromium-$CHROMIUM_VERSION"
STATE_DIR="${LDS_STATE_DIR:?}"
mkdir -p "$STATE_DIR"
DEST="$RUNNER_TEMP/pkg/lds-chromium-$CHROMIUM_VERSION"
df -h / /mnt 2>/dev/null || true

if [ "$STAGE" -gt 1 ] && [ ! -f "$STATE_DIR/tree.tar.zst" ]; then
  echo "::error::stage $STAGE: missing previous stage tree ($STATE_DIR/tree.tar.zst)"
  exit 1
fi
if [ -f "$STATE_DIR/tree.tar.zst" ]; then
  note "restoring the build tree of the previous stage ($(du -h "$STATE_DIR/tree.tar.zst" | cut -f1))"
  zstd -d -c "$STATE_DIR/tree.tar.zst" | tar -xf - -C "$WORK"
  rm -f "$STATE_DIR/tree.tar.zst"
fi

left=$(( JOB_START + BUDGET - $(date +%s) ))
[ "$left" -gt "$MIN_LEFT" ] || { echo "::error::stage $STAGE: no time left to build ($left s)"; exit 1; }
note "building for at most $((left / 60)) min"
build_start=$(date +%s)
set +e
LDS_PREFLIGHT=warn LDS_BUILD_PINNED=1 LDS_CHROMIUM_STAGE=install LDS_BUILD_LOCK="$RUNNER_TEMP/lds-chromium-build.lock" \
  timeout -k 10m -s INT "$left" "$REPO/native/chromium/build.sh" "$WORK" "$DEST" 2>&1 | tee "$RUNNER_TEMP/build.log"
rc=${PIPESTATUS[0]}
set -e
elapsed=$(( $(date +%s) - build_start ))
# the tarball is needed only to extract the sources, which the saved tree carries once patched
if [ -f "$SRC/.lds-patches" ]; then
  rm -f "$WORK/$TARBALL"
fi
df -h / /mnt 2>/dev/null || true

# The licences of what the binary contains, which go with it. CREDITS.html comes last: without it the package is
# incomplete, and release.sh does not publish it.
notices() {
  install -m 644 "$REPO/LICENSE" "$REPO/THIRD_PARTY_NOTICES.md" "$DEST/" || return 1
  local f
  for f in $(sed -n 's#^+++ b/\(.*/LICENSE\)$#\1#p' "$REPO"/native/chromium/patches/*.patch | sort -u); do
    install -D -m 644 "$SRC/$f" "$DEST/licenses/$f" || return 1
  done
  python3 "$SRC/tools/licenses/licenses.py" credits --target-os linux "$RUNNER_TEMP/CREDITS.html" > /dev/null || return 1
  install -m 644 "$RUNNER_TEMP/CREDITS.html" "$DEST/CREDITS.html"
}

if [ "$rc" -eq 0 ] && [ -x "$DEST/chrome" ] && [ -f "$DEST/lds-build.json" ]; then
  # hours of building are not thrown away for it: the tests still run, only the release does not
  notices || echo "::warning::stage $STAGE: the third-party notices are incomplete; this build cannot be released"
  tar -C "$RUNNER_TEMP/pkg" -cf - "lds-chromium-$CHROMIUM_VERSION" | xz -T0 -6 > "$RUNNER_TEMP/pkg/lds-chromium-$CHROMIUM_VERSION-linux-x64.tar.xz"
  (cd "$RUNNER_TEMP/pkg" && sha256sum "lds-chromium-$CHROMIUM_VERSION-linux-x64.tar.xz" > SHA256SUMS && cat SHA256SUMS)
  note "build complete: $(cat "$RUNNER_TEMP/pkg/SHA256SUMS")"
  echo "status=completed" >> "$GITHUB_OUTPUT"
  exit 0
fi
if [ "$rc" -eq 124 ] && [ "$FINAL" != true ]; then
  if [ "$elapsed" -lt $(( left - 5 )) ]; then
    echo "::error::stage $STAGE: build.sh exited with 124 after ${elapsed}s (budget was ${left}s; not a timeout)"
    fail_report
    exit 1
  fi
  if [ ! -f "$SRC/.lds-patches" ] || [ ! -f "$SRC/out/lds/build.ninja" ] || [ ! -s "$SRC/out/lds/.ninja_log" ]; then
    echo "::error::stage $STAGE: time budget used up before Ninja produced a resumable tree"
    fail_report
    exit 1
  fi
  # Ninja stopped on SIGINT with its log and deps saved: the next stage goes on from here.
  last=$(grep -o '^\[[0-9]*/[0-9]*\]' "$RUNNER_TEMP/build.log" | tail -n 1 || true)
  note "time budget used up at ninja step $last; saving the build tree"
  if [ -n "${LDS_SAVE_DIR:-}" ]; then
    SAVE="$LDS_SAVE_DIR"
    mkdir -p "$SAVE"
  else
    # the archive goes to the other filesystem when it has room for it (about a third of the tree)
    need_kb=$(( $(du -sk "$WORK" | cut -f1) / 2 ))
    if [ "$(free_kb "$SMALL")" -gt "$need_kb" ]; then SAVE="$SMALL/lds-state"; else SAVE="$BIG/lds-state"; fi
    sudo mkdir -p "$SAVE" && sudo chown "$(id -u):$(id -g)" "$SAVE"
  fi
  tar --format=posix -C "$WORK" -cf - . | zstd -T0 -3 -q -o "$SAVE/tree.tar.zst"
  ls -la "$SAVE"
  echo "state=$SAVE/tree.tar.zst" >> "$GITHUB_OUTPUT"
  echo "status=running" >> "$GITHUB_OUTPUT"
  exit 0
fi
echo "::error::stage $STAGE: build.sh exited with $rc"
fail_report
exit 1
