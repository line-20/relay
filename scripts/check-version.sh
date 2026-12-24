#!/usr/bin/env bash
#
# Version-sync guard.
#
# The Relay version is hardcoded in several places (plugin.json is the source of truth;
# the marketplace manifest and the two command banners mirror it, because a command can't
# read its own version at runtime — ${CLAUDE_PLUGIN_ROOT} doesn't expand in command bash).
# This script fails if any mirror has drifted, and if the current version has no CHANGELOG
# entry. Run it before a release; it also runs in CI (.github/workflows/version-sync.yml).
#
set -euo pipefail
cd "$(dirname "$0")/.."

canonical="$(jq -r '.version' plugins/relay/.claude-plugin/plugin.json)"
[ -n "$canonical" ] && [ "$canonical" != "null" ] \
  || { echo "✗ could not read .version from plugins/relay/.claude-plugin/plugin.json"; exit 1; }

echo "Source of truth — plugin.json: $canonical"
echo

fail=0
check() { # <label> <actual-version>
  if [ "${2:-}" != "$canonical" ]; then
    printf '  ✗ %-46s %s\n' "$1" "found '${2:-<none>}', expected '$canonical'"
    fail=1
  else
    printf '  ✓ %-46s %s\n' "$1" "$2"
  fi
}

# Mirror 1: marketplace manifest
check ".claude-plugin/marketplace.json" \
  "$(jq -r '.metadata.version' .claude-plugin/marketplace.json 2>/dev/null)"

# Mirrors 2..n: the hardcoded banner version on the "SSDLC workbench" line of each command
for f in plugins/relay/commands/init.md plugins/relay/skills/version/SKILL.md; do
  banner_v="$(grep 'SSDLC workbench' "$f" 2>/dev/null | grep -oE 'v[0-9]+\.[0-9]+\.[0-9]+' | head -1 | sed 's/^v//')"
  check "$f (banner)" "$banner_v"
done

# Pre-release extra: the current version must be documented in the CHANGELOG.
if grep -qE "^## +${canonical//./\\.}( |\$)" CHANGELOG.md; then
  printf '  ✓ %-46s %s\n' "CHANGELOG.md entry" "## $canonical present"
else
  printf '  ✗ %-46s %s\n' "CHANGELOG.md entry" "no '## $canonical' section found"
  fail=1
fi

# claude.ai refuses to install a plugin with a top-level bin/, and `claude plugin validate` doesn't say so.
if [ -e plugins/relay/bin ]; then
  printf '  ✗ %-46s %s\n' "plugins/relay/bin" "claude.ai refuses a top-level bin/ — use scripts/"
  fail=1
fi

# Outside Claude Code a SKILL.md header may only hold these fields; claude.ai can refuse the plugin over any other.
for f in plugins/relay/skills/*/SKILL.md; do
  dir="$(basename "$(dirname "$f")")"
  extra="$(awk 'NR==1{next} /^---$/{exit} /^[A-Za-z_-]+:/{sub(/:.*/,""); print}' "$f" \
           | grep -vxE 'name|description|license|compatibility|metadata|allowed-tools' | paste -sd' ' - || true)"
  if [ -n "$extra" ]; then
    printf '  ✗ %-46s %s\n' "$f" "header field not allowed on claude.ai: $extra"; fail=1
  fi
  if ! grep -qxE "name: $dir" "$f"; then
    printf '  ✗ %-46s %s\n' "$f" "needs 'name: $dir' (the folder's name)"; fail=1
  fi
done

echo
if [ "$fail" -ne 0 ]; then
  echo "✗ version drift — bring every location in line with plugin.json ($canonical), then re-run."
  exit 1
fi
echo "✓ all version strings match $canonical"
