# /release

Cut a new release of the `sudorev/tap` Homebrew tap. The setup app is not in this tap: it is
released from the private `SudoRev/apps` repo.

## Usage

```
/release [VERSION]
/release --check        # just audit what needs releasing, no changes
```

If VERSION is omitted, ask the user for it (e.g. `1.0.1`).

---

## Pre-flight: detect what actually needs releasing

Before doing anything, run this audit so you know what's changed:

```bash
# 1. What changed in sibling repos since the last tap tag?
LAST_TAG=$(git describe --tags --abbrev=0 2>/dev/null || echo "none")
echo "Last tap tag: $LAST_TAG"

git -C ../earlbear-clis        log --oneline $(git ls-remote ../earlbear-clis HEAD | cut -f1)..HEAD -- 2>/dev/null | head -10 || true
git -C ../earlbear-claude-agent log --oneline HEAD~5..HEAD -- bin/agent-cli 2>/dev/null | head -5 || true
git -C ../earlbear-claude-plugin-marketplace log --oneline HEAD~5..HEAD 2>/dev/null | head -5 || true
```

Use this output to decide:
- Sibling repos have new commits → tap release needed
- None → nothing to do; confirm with user before aborting

---

## Tap release (Formula/*.rb)

### A1. Sync sources

```bash
make sync-sources
git diff src/   # review what changed
```

If nothing changed in `src/`, confirm with user — the source repos may not have been updated.

### A2. Validate

```bash
make validate-audit    # ~30s — Ruby syntax + Homebrew policy
make validate-docker   # ~5min — full brew install in Docker
```

Fix any failures before proceeding. Do NOT release a broken tap.

### A3. Tag and push

```bash
git add -A
git commit -m "chore: sync sources + bump to vVERSION"
make bump-and-release VERSION=<VERSION>
```

`bump-and-release` creates an annotated tag, pushes it, creates a GitHub Release,
and uploads plugin binaries.

### A4. Patch formula sha256

Wait ~30s for the GitHub tarball to be available, then:

```bash
curl -sL https://github.com/SudoRev/homebrew-tap/archive/refs/tags/vVERSION.tar.gz \
  -o /tmp/tap-vVERSION.tar.gz
NEW_SHA=$(shasum -a 256 /tmp/tap-vVERSION.tar.gz | awk '{print $1}')
echo "sha256: $NEW_SHA"
```

Update **every** `Formula/*.rb` (all 7 share the same tarball url+sha256):
- `url`: replace old version tag → new
- `sha256` (first one, not resource sha256s): replace old hash → new

```bash
OLD_TAG="v1.0.0"   # previous tag
NEW_TAG="vVERSION"

for f in Formula/*.rb; do
  sed -i '' \
    "s|homebrew-tap/archive/refs/tags/${OLD_TAG}.tar.gz|homebrew-tap/archive/refs/tags/${NEW_TAG}.tar.gz|g" \
    "$f"
  # Replace the top-level sha256 (first occurrence only — not resource sha256s)
  awk -v old="$OLD_SHA" -v new="$NEW_SHA" \
    'NR==1,/sha256 "'"$OLD_SHA"'"/{sub(/sha256 "'"$OLD_SHA"'"/, "sha256 \"" new "\"")} {print}' \
    "$f" > "$f.tmp" && mv "$f.tmp" "$f"
done

git add Formula/
git commit -m "fix: update formula url+sha256 to vVERSION"
git push
```

> **Tip:** Verify with `grep -h "sha256\|url" Formula/*.rb | head -16` — all 7 should have the same new hash.

---

## Release checklist

- [ ] Pre-flight audit run — know what's actually changing
- [ ] `make validate-audit` green
- [ ] `make validate-docker` green
- [ ] Formula sha256 patched with real tarball hash
- [ ] `grep -h "sha256\|url" Formula/*.rb | head -16` — all 7 formulas have same hash
- [ ] Pushed and `brew update && brew upgrade sudorev/tap/sudodeck` works (spot check)

## Notes

- The Docker Dockerfile patches sha256 at build time, so `validate-docker` passes even
  with stale hashes. Always patch the real sha256 before tagging.
- Formula sha256s all point to the same tap tarball — one `curl` + one hash, applied to
  all 7 `Formula/*.rb`. Resource sha256s (inside `sudodeck.rb`) are PyPI hashes and
  never change on a tap release.
- Installer releases in `SudoRev/apps` are tagged `installer-vX.Y.Z` (not `vX.Y.Z`).
  The tap's own releases are tagged `vX.Y.Z`. These are independent and can move at
  different cadences.
- If releasing a new formula, run `/add-formula` first and get it Docker-validated
  before including in a tap release.

## GitHub tarball caching — when sha256 stays the same across tags

GitHub generates tarballs deterministically. If two tags point to commits whose
**packaged file trees are identical** (e.g. commits only touched `validation/`,
`docs/`, `.claude/` — nothing in `Formula/` or `src/`), the archive bytes will be
byte-for-byte identical and produce the same sha256.

**How to detect this:** after tagging, if `shasum` of the new tarball == old tarball:
```bash
# Quick check: did any Formula/ or src/ files change between the two tags?
git diff v1.0.0..v1.1.0 -- Formula/ src/ wrappers/
```
- If **empty**: sha256 is legitimately unchanged. Still update the `url` line in
  every formula to point at the new tag (cosmetic, but keeps formulas honest).
- If **non-empty**: GitHub should produce a different tarball. Wait 60s and re-download;
  if still identical, something went wrong with the tag (check `git rev-parse vTAG^{}`
  matches what GitHub shows).

**State after v1.2.0 (current):**
- All 8 `Formula/*.rb` urls → `v1.2.0`
- All 8 `Formula/*.rb` sha256 → `1613bb363d5106328b1837dc6eced11020200b93474baa0015972e99e78d1a74`
