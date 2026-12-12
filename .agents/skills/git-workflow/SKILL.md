---
name: git-workflow
description: Prepare and publish a Rebase feature PR, or recover branch state after an interrupted session.
---

1. Inspect Git status, worktrees, the remote dev tip and relevant PRs. Preserve uncommitted work. Use a separate worktree if switching would mix unrelated changes. Fetch dev and create a short-lived feature branch from `origin/dev`.
2. Run `./scripts/check.sh`. Stage explicit paths and review the staged patch for unrelated files and credentials. Commit conventionally with Vinil Shah as primary author. Add this trailer after a blank line to commits materially assisted by Codex.

   ```text
   Co-authored-by: Codex <199175422+chatgpt-codex-connector[bot]@users.noreply.github.com>
   ```

3. Push the feature branch and open a PR against dev. Record the validation and remaining limitations. The owner merges and keeps the trailer in any squash commit.
4. On resumption, compare the local branch and remote PR head before publishing. Confirm the actual merged revision before starting dependent work. If an older PR has already merged, account for any unpublished commits separately.
