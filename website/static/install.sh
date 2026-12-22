#!/bin/sh
# Installs Review By Robot on Railway, or upgrades it:
#
#   curl -fsSL https://pr-reviewer-docs.up.railway.app/install.sh | sh
#
# It downloads the newest version into a temporary directory and starts deploy/railway/setup.ts
# there, which asks before it creates or changes anything. Nothing stays on your computer, apart
# from your sign-in to Railway in ~/.railway.
#
#   REVIEWER_REF=<branch, tag or commit>   another version than the newest
set -eu

main() {
  repo=teamwebhq/reviewer
  ref=${REVIEWER_REF:-main}

  for tool in curl tar node npm; do
    command -v "$tool" >/dev/null 2>&1 || stop "This needs $tool. $(where "$tool")"
  done
  node -e 'const [a, b] = process.versions.node.split("."); process.exit(a > 22 || (a == 22 && b >= 18) ? 0 : 1)' ||
    stop "This needs Node.js 22.18 or newer, and you have $(node --version). $(where node)"

  dir=$(mktemp -d "${TMPDIR:-/tmp}/reviewbyrobot.XXXXXX")
  trap 'rm -rf "$dir"' EXIT
  trap 'exit 130' INT TERM

  echo "Getting Review By Robot…"
  # Ask for the commit first, so that the reviewer knows which version it is.
  commit=$(curl -fsSL -H 'Accept: application/vnd.github.sha' "https://api.github.com/repos/$repo/commits/$ref") ||
    stop "GitHub didn't answer, or there is no version called $ref. Try again in a while."
  curl -fsSL "https://codeload.github.com/$repo/tar.gz/$commit" | tar -xz -C "$dir" --strip-components 1
  (cd "$dir/deploy/railway" && npm ci --omit=dev --no-audit --no-fund --loglevel=error >/dev/null) ||
    stop "npm couldn't install what the setup needs."

  # This script may come in through a pipe, so take the answers from the terminal.
  if [ "$*" = --yes ] || ! (: </dev/tty) 2>/dev/null; then
    REVIEWER_COMMIT=$commit node "$dir/deploy/railway/setup.ts" "$@"
  else
    REVIEWER_COMMIT=$commit node "$dir/deploy/railway/setup.ts" "$@" </dev/tty
  fi
}

where() {
  case $1 in node | npm) echo "Get it from https://nodejs.org" ;; esac
}

stop() {
  echo "$1" >&2
  exit 1
}

# At the end, so that a download that breaks off halfway does nothing.
main "$@"
