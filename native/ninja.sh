# Shared by the native build scripts. An older Ninja can delete newer build logs
# even in a dry run. Probe copies of the format headers before opening the real directory.
check_ninja_cache() {
  local ninja="$1" out="$2" probe warnings
  if [ ! -s "$out/.ninja_log" ] && [ ! -s "$out/.ninja_deps" ]; then
    return 0
  fi
  probe="$(mktemp -d)"
  printf '%s\n' 'build lds-cache-probe: phony' > "$probe/build.ninja"
  if [ -s "$out/.ninja_log" ]; then
    head -n 1 "$out/.ninja_log" > "$probe/.ninja_log"
  fi
  if [ -s "$out/.ninja_deps" ]; then
    head -c 16 "$out/.ninja_deps" > "$probe/.ninja_deps"
  fi
  if ! warnings="$(LC_ALL=C "$ninja" -C "$probe" -n lds-cache-probe 2>&1 >/dev/null)" || [ -n "$warnings" ]; then
    rm -r "$probe"
    printf '%s\n' "$ninja cannot read the Ninja cache in $out" "$warnings" \
      'Use LDS_NINJA=/path/to/the/compatible/ninja and retry.' >&2
    return 1
  fi
  rm -r "$probe"
}
