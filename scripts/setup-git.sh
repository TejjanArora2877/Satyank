#!/bin/sh
# Sets up a clone for the GitLab-first workflow in CONTRIBUTING.md. Run once per clone,
# from the repository root (Git Bash on Windows):
#
#     sh scripts/setup-git.sh
#
# - origin fetches from and pushes to GitLab only
# - github is kept as a fetch-only remote (pushing to it is refused)
# - the pre-push hook in .githooks refuses pushes to main and to GitHub
set -e

GITLAB_URL="https://gitlab.com/3cs3/Satyank.git"
GITHUB_URL="https://github.com/TejjanArora2877/Satyank.git"

cd "$(git rev-parse --show-toplevel)"

if git remote get-url origin > /dev/null 2>&1; then
  git remote set-url origin "$GITLAB_URL"
  # Drop extra push URLs (for example one that also pushed to GitHub)
  git config --unset-all remote.origin.pushurl || true
else
  git remote add origin "$GITLAB_URL"
fi

if git remote get-url github > /dev/null 2>&1; then
  git remote set-url github "$GITHUB_URL"
else
  git remote add github "$GITHUB_URL"
fi
git remote set-url --push github "no-pushing-to-github-see-CONTRIBUTING.md"

git config core.hooksPath .githooks
chmod +x .githooks/pre-push 2> /dev/null || true

git fetch origin
git branch --set-upstream-to=origin/main main > /dev/null 2>&1 || true

echo
git remote -v
echo
echo "Done: origin is GitLab, github is fetch-only, and pushes to main or GitHub are refused."
