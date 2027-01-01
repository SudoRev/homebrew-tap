#!/usr/bin/env bash
# The sudoshop wrapper tells the container who runs it, and replaces an image older than the lock on
# real stores. The image counts as Claude unless told otherwise, so a wrapper that says nothing would
# stop a person from changing their own store. Stand-in `brew` and `docker`; offline, made-up values.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
WRAPPER="$ROOT/wrappers/sudoshop/wrapper.sh"

pass=0; fail=0
check() { if [ "$2" = 0 ]; then printf '  \033[32m✓\033[0m %s\n' "$1"; pass=$((pass+1)); else printf '  \033[31m✗\033[0m %s (%s)\n' "$1" "$out"; fail=$((fail+1)); fi; }

tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin" "$tmp/cfg"
printf '#!/bin/bash\necho stand-in\n' > "$tmp/bin/brew"
printf 'SHOPIFY_STORE_URL=https://file.invalid\n' > "$tmp/cfg/.env"
# LABEL: what the image says about its lock ("none" = no image). BUILD_TO: the label after a build ("" = it fails).
cat > "$tmp/bin/docker" <<'D'
#!/bin/bash
label=$(cat "$STATE")
case "$1" in
  image) [ "$label" = none ] && exit 1; case "$*" in *store-lock*) echo "$label" ;; esac ;;
  build) echo built >&2; [ -n "${BUILD_TO:-}" ] || exit 1; echo "$BUILD_TO" > "$STATE" ;;
  run) echo "docker $*" ;;
esac
D
chmod +x "$tmp/bin/brew" "$tmp/bin/docker"

run() { # run <label> NAME=value...
  echo "$1" > "$tmp/state"; shift
  out="$(env -u CLAUDECODE -u STORE_YES STATE="$tmp/state" PATH="$tmp/bin:$PATH" SUDOREV_CONFIG_DIR="$tmp/cfg" \
    "$@" bash "$WRAPPER" shop info 2>&1)"; rc=$?
}
has() { case "$out" in *"$1"*) return 0 ;; *) return 1 ;; esac; }

echo "== sudoshop wrapper: who runs it, and how old the image is =="
run 2;                       [ $rc = 0 ] && has "-e CLAUDECODE= " && ! has built; check "a person: the container is told it is not Claude" $?
run 2 CLAUDECODE=1 STORE_YES="2026-01-02 shop: yes"; has "-e CLAUDECODE=1 " && has "STORE_YES=2026-01-02 shop: yes"; check "Claude: the container is told, and gets the yes" $?
run none BUILD_TO=2;         [ $rc = 0 ] && has built && has "docker run"; check "no image: builds it" $?
run "" BUILD_TO=2;           [ $rc = 0 ] && has built && has "docker run"; check "an image without the lock: rebuilt" $?
run "";                      [ $rc = 0 ] && has build_failed && has "docker run"; check "the rebuild fails: a person goes on" $?
run "" CLAUDECODE=1;         [ $rc = 3 ] && has IMAGE_OLD && ! has "docker run"; check "the rebuild fails: Claude stops" $?
run none;                    [ $rc = 3 ] && ! has "docker run"; check "no image and no build: stops" $?

echo "$pass passed, $fail failed"; [ "$fail" = 0 ]
