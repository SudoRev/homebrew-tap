#!/usr/bin/env bash
# A machine set up before the company's name changed keeps its settings and loses its old plugins.
# Stand-in `brew`, `docker` and `claude` commands print what they were asked. Offline, made-up values.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
pass=0; fail=0
ok()  { printf '  \033[32m✓\033[0m %s\n' "$1"; pass=$((pass+1)); }
bad() { printf '  \033[31m✗\033[0m %s\n' "$1"; fail=$((fail+1)); }
has() { case "$out" in *"$1"*) ok "$2" ;; *) bad "$2 ($out)" ;; esac; }

tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin" "$tmp/home/.config/earlbear" "$tmp/home/.config/sudorev" "$tmp/old-sync"
printf '#!/bin/bash\necho stand-in\n' > "$tmp/bin/brew"
printf '#!/bin/bash\n[ "$1 $3" = "image -f" ] && echo 2\n[ "$1" = image ] && exit 0\necho "docker $*"\n' > "$tmp/bin/docker"
printf 'EBDOCS_SYNC_DIR=%s\n' "$tmp/old-sync" > "$tmp/home/.config/earlbear/.env"

echo "== settings only in the old folder, and an empty new folder =="
chmod +x "$tmp"/bin/*
for tool in sudojira sudodocs sudoshop; do
  out="$(env -u SUDOREV_CONFIG_DIR -u EARLBEAR_CONFIG_DIR HOME="$tmp/home" PATH="$tmp/bin:$PATH" \
    bash "$ROOT/wrappers/$tool/wrapper.sh" x 2>&1)"
  has "--env-file $tmp/home/.config/earlbear/.env" "$tool reads the old folder"
  [ "$tool" = sudodocs ] && has "-v $tmp/old-sync:/sync" "sudodocs reads its sync folder under the old setting name"
done

echo "== plugins under the marketplace's old name =="
mkdir -p "$tmp/market/.claude-plugin" "$tmp/earlbear/marketplace-claude-plugins" "$tmp/Cellar/earlbear-plugins/1.2.0/libexec/marketplace"
printf '{"name":"m","plugins":[{"name":"one"}]}' > "$tmp/market/.claude-plugin/marketplace.json"
cat > "$tmp/bin/claude" <<C
#!/bin/bash
case "\$*" in
  "plugin marketplace list --json") cat "$tmp/list.json" ;;
  *) echo "claude \$*" ;;
esac
C
chmod +x "$tmp/bin/claude"
plugins() {   # plugins <the old entry's source lines>
  printf '[\n  {\n    "name": "sudorev-claude-plugins",\n    "source": "github",\n    "repo": "SudoRev/marketplace-claude-plugins",\n    "installLocation": "%s"\n  },\n  {\n    "name": "earlbear-claude-plugins",\n%s\n  }\n]\n' "$tmp/market" "$1" > "$tmp/list.json"
  out="$(PATH="$tmp/bin:$PATH" bash "$ROOT/scripts/install-plugins.sh" 2>&1)"
}
gone="claude plugin marketplace remove earlbear-claude-plugins
Removed"
plugins '    "source": "github",
    "repo": "EarlBear/marketplace-claude-plugins"'
has "$gone" "the old GitHub one is removed"
plugins "    \"source\": \"directory\",
    \"path\": \"$tmp/Cellar/earlbear-plugins/1.2.0/libexec/marketplace\""
has "$gone" "the copy from the old Homebrew formula is removed"
plugins "    \"source\": \"directory\",
    \"path\": \"$tmp/earlbear/marketplace-claude-plugins\""
has "each loads twice" "a developer's own checkout is kept, with a note"
case "$out" in *"$gone"*) bad "a developer's own checkout was removed" ;; esac

echo "$pass passed, $fail failed"
[ "$fail" -eq 0 ]
