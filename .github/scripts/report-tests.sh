#!/usr/bin/env bash
# The failures of a pytest run (-rfE) as annotations, which a reader without access to the job's log still sees:
#   report-tests.sh LOG EXIT_CODE
# First the names of all failed tests, then the assertion lines of the first tests, one per different error. A step
# shows 10 annotations of at most 4096 bytes each, one of them its own "exit code": at most 3 with names, 5 with lines.
set -euo pipefail
LOG="${1:?log required}" RC="${2:?exit code required}"
# text from the log may not start a workflow command: %, CR and LF are escaped, every message stays one line
annotate() { sed -e 's/%/%25/g' -e 's/\r/%0D/g' | cut -c1-300 | awk -v h="$1" 'BEGIN {printf "::error::%s", h} {printf "%%0A%s", $0} END {print ""}'; }

if [ "$RC" -eq 124 ]; then
  tail -n 5 "$LOG" | annotate "tests: the time limit ended the run"
fi
# names without the folder and the error, as many as fit into 3 annotations of 3300 bytes; the counts come first
{ grep -E '^(=+ )?[0-9]+ (passed|failed|error).* in [0-9.]+s' "$LOG" | tail -n 1 || true
  grep -E '^(FAILED|ERROR) ' "$LOG" | sed -E 's/ - .*//; s#^(FAILED|ERROR) (tests/)?(integration/)?#\1 #' || true
} | cut -c1-200 | awk '{ size += length($0) + 3; part = int(size / 3300); if (part < 3) print part "\t" $0 }' > "$LOG.names"
for part in 0 1 2; do
  grep -q "^$part"$'\t' "$LOG.names" || continue
  grep "^$part"$'\t' "$LOG.names" | cut -f 2- | annotate "tests failed (exit $RC), list $((part + 1))"
done
# pytest's sections: a header "____ test_name ____", then lines that start with "E  " and the place "file:line: Error"
awk '
  # an error seen before (the same first line at the same place) is one cause: it takes no second annotation
  function flush() {
    if (name == "" || first == "" || ((first, place) in seen) || n >= 5) return
    seen[first, place] = 1; n++; printf "%s", section(n)
  }
  function section(k,  i, out) { for (i = 1; i <= count; i++) out = out k "\t" name "\t" line[i] "\n"; return out }
  /^_+ .* _+$/ { flush(); gsub(/^_+ | _+$/, ""); name = $0; first = place = ""; count = 0; next }
  /^=+ (short test summary|warnings summary|slowest)/ { flush(); name = "" }
  name != "" && /^E  / && first == "" { first = $0 }
  name != "" && /^[A-Za-z0-9_\/.-]+\.py:[0-9]+: / { place = $0 }
  name != "" && (/^E  / || /^[A-Za-z0-9_\/.-]+\.py:[0-9]+: /) && count < 12 { line[++count] = $0 }
' "$LOG" > "$LOG.failures" || true
for i in 1 2 3 4 5; do
  title=$(awk -F '\t' -v i="$i" '$1 == i {print $2; exit}' "$LOG.failures")
  [ -n "$title" ] || continue
  awk -F '\t' -v i="$i" '$1 == i {sub(/^[^\t]*\t[^\t]*\t/, ""); print}' "$LOG.failures" | annotate "$(printf '%s' "$title" | tr -cd 'A-Za-z0-9_.[] -')"
done
