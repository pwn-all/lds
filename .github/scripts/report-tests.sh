#!/usr/bin/env bash
# The failures of a pytest run (-rfE) as annotations, which a reader without access to the job's log still sees:
#   report-tests.sh LOG EXIT_CODE
# One annotation names the failed tests, further ones carry the assertion lines of each, at most nine (a step shows 10).
set -euo pipefail
LOG="${1:?log required}" RC="${2:?exit code required}"
# text from the log may not start a workflow command: %, CR and LF are escaped, every message stays one line
annotate() { sed -e 's/%/%25/g' -e 's/\r/%0D/g' | cut -c1-400 | awk -v h="$1" 'BEGIN {printf "::error::%s", h} {printf "%%0A%s", $0} END {print ""}'; }

if [ "$RC" -eq 124 ]; then
  tail -n 5 "$LOG" | annotate "tests: the time limit ended the run"
fi
grep -E '^(FAILED|ERROR) |^[0-9]+ (passed|failed)|^=+ .*(passed|failed|error)' "$LOG" | head -n 80 | annotate "tests failed (exit $RC)" || true
# pytest's sections: a header "____ test_name ____", then lines that start with "E  " and the place "file:line: Error"
awk '
  /^_+ .* _+$/ { gsub(/^_+ | _+$/, ""); if (n < 8) { n++; name[n] = $0 } else n = 99; next }
  /^=+ (short test summary|warnings summary|slowest)/ { n = 0 }
  n >= 1 && n <= 8 && (/^E  / || /^[A-Za-z0-9_\/.-]+\.py:[0-9]+: /) && lines[n] < 12 { lines[n]++; print n "\t" name[n] "\t" $0 }
' "$LOG" > "$LOG.failures" || true
for i in 1 2 3 4 5 6 7 8; do
  title=$(awk -F '\t' -v i="$i" '$1 == i {print $2; exit}' "$LOG.failures")
  [ -n "$title" ] || continue
  awk -F '\t' -v i="$i" '$1 == i {sub(/^[^\t]*\t[^\t]*\t/, ""); print}' "$LOG.failures" | annotate "$(printf '%s' "$title" | tr -cd 'A-Za-z0-9_.[] -')"
done
