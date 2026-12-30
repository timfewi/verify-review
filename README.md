# verify-review 2

Request an independent review of a Git change. Choose the reviewer per request. By default, Codex implementations go to Claude and Claude implementations go to Codex. The reviewer receives the commit goal, criteria, revision metadata and patch. Optional snapshots add dependency file IDs and selected source excerpts.

## Desktop installation

Use Python 3.10+ and Git. From the trusted standalone source directory, run `python3 -I scripts/package_desktop.py`. Alternatively, extract `verify-review-desktop.zip` to a permanent directory and use that directory in place of `./build/desktop`. Keep the hidden marketplace folders.

For [Codex](https://developers.openai.com/plugins/build/plugins), register and install the local plugin.

```sh
codex plugin marketplace add ./build/desktop
codex plugin add verify-review@verify-review-local
```

For [Claude Code](https://code.claude.com/docs/en/plugins/install), including local Code sessions, run the following command.

```sh
claude plugin install verify-review --marketplace ./build/desktop
```

Start a fresh session and select the desktop-review skill. For example, ask it to review staged changes with a fresh native agent and explain the intended behavior. Native mode needs host delegation. It makes no separate provider call from the helper. An independent-provider policy still applies. The packaged helper reads `~/.config/verify-review/config.toml` outside the plugin cache. A trusted standalone V2 installation takes precedence when selected by the skill.

### Claude Desktop chat

Install `build/verify-review.mcpb` through the [desktop extension settings](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop). Select a trusted Git root with staged changes. Python and Git must be accessible to the app. Windows uses the Python launcher. The extension supports staged text changes only and ignores custom settings and commands.

By default, `verify_review_plan` returns file names, part count and digest to the chat. The optional sharing switch enables `verify_review_packet`. Before enabling it, inspect staged code and deletions locally and confirm permission to share them. Any permitted caller with the latest plan digest can then fetch the code one part at a time. Disable sharing when finished. The chat extension makes no independent review claim and does not commit or merge.

## Try it locally

Use Python 3.10+ and Git. Set `SKILL_DIR` to the absolute path of this directory and run these commands from the root of a trusted Git repository with staged changes.

```sh
review="$SKILL_DIR/scripts/verify.py"
python3 -I "$review" --doctor --author codex
python3 -I "$review" --author codex --goal "Allow zero and reject negative counts" --split --plan
python3 -I "$review" --author codex --goal "Allow zero and reject negative counts" --split --readable
```

Use the actual implementer for `--author`. The diagnostic checks the selected reviewer setup. Planning and preview work locally even if the reviewer is unavailable. The plan shows file coverage, request sizes, exclusions and pending checks. Before the first commit, staged changes are compared with the empty Git tree. Untracked files are excluded. Use `--worktree` for tracked work in progress or `--base origin/main` for an integrated branch.

A preview deliberately exits 2. Inspect **every part**, including deletions, for secrets and scope. Confirm permission to send the code to the selected reviewer. Only then repeat the same arguments, replacing `--readable` with `--send SHA256` using the printed digest. A changed candidate needs a new preview. Each request is limited to 250000 encoded bytes. Splitting keeps files intact.

Only a completed send with exit 0 means the reviewer passed the candidate. Exit 1 indicates findings. Any other result leaves the review incomplete. Run project tests separately. Review never grants permission to commit or merge.

## Native handoff

For a review inside the host agent, keep the same author, goal and scope. Use `--reviewer native --split --readable`, inspect the preview, then replace `--readable` with `--handoff DIGEST`. The output contains review instructions and one or more packets. Both calls exit 2 because the host still needs to perform the review. The desktop skill requests a fresh read-only subagent per part. A native result is advisory. Use an independent provider when required.

## Choose the agent

The author and reviewer are independent choices. Pass any short agent ID to `--author`. The built-in reviewers are `codex` and `claude`. Use `--list-reviewers` to see configured names and `--doctor --reviewer NAME` to check a single setup.

```sh
python3 -I "$review" --author codex --reviewer claude --goal "Handle empty input" --plan
python3 -I "$review" --author codex --reviewer codex --goal "Handle empty input" --plan
python3 -I "$review" --author cursor --reviewer codex --goal "Handle empty input" --plan
```

A same-agent review starts a fresh session. The model may share the implementer's blind spots. For a single-agent setup, put `reviewer = "codex"` or `reviewer = "claude"` at the top of `config.toml`. An explicit flag always takes priority. With `auto`, authors outside the built-in pair require an explicit reviewer. There is no automatic failover. Changing the author or reviewer requires a new preview.

## Connect another reviewer

Add a table to your private `config.toml`. Each table defines one reviewer ID. Use `--reviewer my-agent` to select this example after replacing the executable path.

```toml
[reviewers.my-agent]
command = ["/absolute/path/to/reviewer-launcher", "--json"]
model = "default"
effort = "default"
```

Use a trusted launcher outside the repository. This is a host command. It takes responsibility for authentication, isolation, timeout cleanup and starting a fresh read-only agent without prior conversation state. The built-in Bubblewrap and Docker Sandboxes backends apply only to the built-in agents. An empty working directory and minimal environment alone provide no filesystem isolation.

- The helper runs the argument array directly once per part, with a temporary home. Credentials and session variables are omitted. Never put secrets in command arguments.
- The launcher reads one JSON object on stdin. `instructions` contains the review prompt. `candidate` contains one approved packet, including the requested model and effort. Keep untrusted candidate data separate from instructions.
- Return one JSON object on stdout with `verdict` (`pass`, `block` or `incomplete`), nonempty `summary` and `reasoning` strings, and `findings` as an array of nonempty strings. A pass requires an empty findings array. Exit zero for a completed response. Invalid output, timeout or a nonzero exit leaves the review incomplete.

## Choose a reviewer environment

- On NixOS the default uses Bubblewrap with trusted Nix CLI installations and their existing local logins. Check both routes with `--doctor`.
- Elsewhere the default uses [Docker Sandboxes](https://docs.docker.com/sandboxes-cli/install/). Set up `sbx`, VM support and the selected agent's login first. The helper requests a new sandbox for each part, sends the packet on stdin and requests cleanup. It does not install software or sign in for you.

To override the backend, models, effort or limits, copy [config.example.toml](config.example.toml) to the ignored `config.toml` beside the skill. TOML requires Python 3.11+. Keep login credentials separate. The default prompt requests a verdict in 90 seconds. Each reviewer process has a 1800-second limit.

## Optional snapshots

The optional Blood 0.0.26 build is unverified for this release. The portable Git path has passed the test suite without a Blood binary.

Use `--snapshot` for one run or enable `[snapshot].enabled` in the private configuration. Context excerpts and native handoff enable snapshots automatically. Both portable Git and Blood rebuild the exact candidate and verify the patch. Git needs no separate compiler. To build the optional Blood helper on x86-64 Linux with Nix, run from this directory.

```sh
mkdir -p build
nix build --out-link build/tools path:./nix
nix develop path:./nix -c blood --frozen build -o build/review-core
```

Use `--criterion` for observable requirements and `--context src/counter.py:1-20` to include relevant candidate lines. The snapshot records nearby manifests and lockfiles by Git blob ID. Dependency hints use [filename patterns](scripts/manifest-patterns.txt) and optional extra `snapshot.manifest_patterns`. Missing a manifest does not exclude it from the Git tree. Only IDs are included automatically. The local plan can suggest exact paths from added imports for staged or tracked changes. Dependencies are never installed by the snapshot builder. Submodules are recorded as pinned commits without their contents. A changed pin needs `--submodule PATH`, and its code needs a review of its own.

No local checks are enabled by default. To run a trusted read-only check on a temporary candidate copy, configure `[checks.NAME]` with a marker file and command in your private configuration. This option requires snapshots and a Linux systemd user session. Optional Sangulum support prepares a disposable fork for merge checks. See [SKILL.md](SKILL.md) for the workflow, trust assumptions and manual build instructions.
