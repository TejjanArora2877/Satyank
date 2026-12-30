# Contributing to Satyank

All work happens on **GitLab**: <https://gitlab.com/3cs3/Satyank>. GitHub
(<https://github.com/TejjanArora2877/Satyank>) is a read-only copy that GitLab updates
by itself, so both `main` branches are always the same commit.

**Why:** when changes were merged on both sites, the two `main` branches drifted apart.
Both sides then added a different database migration with the same number, and it took
a manual merge and a renumbering to fix.

## The rules

1. **Never push to `main`.** Every change goes on its own branch.
2. **Push branches to GitLab only.** Never push to GitHub, and don't open pull requests
   there: they are closed automatically.
3. **Merge only through a GitLab merge request.** Once it's merged, GitLab copies `main`
   to GitHub within a few minutes.

GitLab's branch protection rejects direct pushes to `main`. The setup script below also
stops pushes to `main` and to GitHub on your machine before they're sent.

## One-time setup (each clone)

```sh
git clone https://gitlab.com/3cs3/Satyank.git
cd Satyank
sh scripts/setup-git.sh        # on Windows, run it in Git Bash
```

The script:

- points `origin` at GitLab, for both fetching and pushing;
- adds `github` as a remote you can only fetch from;
- turns on the `pre-push` hook in `.githooks/`.

If you already have a clone that pushes to GitHub, or to both sites, run the script
in it too.

## Making a change

```sh
git switch main
git pull                       # main from GitLab
git switch -c feat/short-name  # or fix/..., docs/...
# ... work, commit ...
git push -u origin feat/short-name
```

Then open a merge request on GitLab (the push prints a link) into `main`. Before you
merge it:

- **Tests pass.** GitHub Actions runs the test suite on every branch GitLab copies over,
  so check your branch under <https://github.com/TejjanArora2877/Satyank/actions>.
  GitLab CI runs only when started by hand (see `.gitlab-ci.yml`).
- **The branch is up to date with `main`.** Run `git pull origin main` on your branch, or
  use GitLab's "Rebase" button, then check the tests again.
- **Your migration numbers are still free.** If you added a schema migration
  (`backend/app/migrations.py`), make sure nobody merged a migration with the same number
  first. If someone did, renumber yours before merging; never renumber a migration that
  is already on `main`. `tests/test_migrations.py` fails if two migrations share a
  number.

After merging, delete the branch.

## Maintainers: settings that enforce this

These are set once in the web interfaces, not in the code.

**GitLab, Settings → Repository**

- *Protected branches*: `main`, with *Allowed to merge* set to Maintainers (or
  Developers + Maintainers) and *Allowed to push and merge* set to **No one**.
- *Mirroring repositories*: add `https://github.com/TejjanArora2877/Satyank.git`,
  direction **Push**, authentication by password, with a GitHub fine-grained personal
  access token as the password. The token needs only this repository and *Contents:
  Read and write*. Leave *Mirror only protected branches* off, so every branch reaches
  GitHub Actions.

**GitHub, Settings**

- *Rules → Rulesets*: a ruleset for `main` that blocks force pushes and deletion and
  allows updates only through the bypass list. Add the account that owns the mirror
  token to the bypass list.
- *Actions*: `gitlab-only.yml` closes pull requests opened on GitHub; nothing to set up.
