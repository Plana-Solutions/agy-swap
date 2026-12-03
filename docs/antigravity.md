# Antigravity CLI accounts

Install [Google Antigravity CLI](https://antigravity.google/docs/cli/overview) 1.5.22 or newer and make it available on `PATH`. Set `AGY_SWAP_AGY` to an absolute executable path to choose a specific installation. From this checkout, run `uv tool install .` to install `plana-agyswap` and its `agyswap` command.

```bash
agyswap login --alias work
agyswap login --alias personal
agyswap list
agyswap switch 2
agyswap status
agyswap run
agyswap run work -- --resume
agyswap watch
```

Choose Google OAuth during each sign-in and quit `agy` when done. The first slot becomes active. `login` saves the email Antigravity reports through its [status line](https://antigravity.google/docs/cli/statusline/) and shows it in the account list and Watch. For an existing slot, run `login ACCOUNT` and quit once the Antigravity prompt appears. Use `login --email ADDRESS` to supply the label yourself. The status-line hook applies for the login session. Antigravity handles account selection in the browser. The `add` command also starts Antigravity sign-in.

## Switch and organize accounts

- `switch ACCOUNT` selects a slot by number, alias, or email label for future `agyswap run` launches. If several slots show the same email, choose by slot or alias. A bare `switch` cycles through enabled slots in number order. Use `disable ACCOUNT` and `enable ACCOUNT` to control that rotation. Disabled accounts remain available for explicit selection.
- `alias ACCOUNT ALIAS` names a slot. Use `alias ACCOUNT --unset` to clear it. `move ACCOUNT SLOT` assigns a slot number and exchanges accounts when the destination is occupied. `swap ACCOUNT ACCOUNT` exchanges two existing slots.
- `map ACCOUNT [DIRECTORY]` makes a bare `agyswap run` choose that account in the directory and its descendants. Bindings follow the profile when slots move. Use `map` to list bindings and `unmap [DIRECTORY]` to remove one. An explicit `run ACCOUNT` takes precedence over a binding.
- `remove ACCOUNT` deletes the local profile, its sign-in, and its mappings. Close sessions for that profile and let any quota checks finish first.

Named profiles created with `login work` keep their names and sign-ins. `use ACCOUNT` and `run --profile ACCOUNT` are still accepted. Each running session keeps the profile it started with. To route bare `agy` through the selected account in a Bash or Zsh terminal, use `alias agy='agyswap run --'`.

If an older profile name is numeric and matches another account's slot, use `profile:NAME` or `slot:NUMBER` to identify the account explicitly, for example `agyswap switch profile:2`.

## Check quota

Run `agyswap` with no arguments to open the dashboard or `agyswap watch` to open the live monitor directly. Press `s` to pick an account in either view. Theme changes apply to the CLI and dashboard. You can also set them with `agyswap config set ui.theme dark`.

`list` and `status` draw usage bars and reset times for each reported quota window. Count-based quotas show the remaining count. `usage ACCOUNT` prints the remaining quota for one account. `list --json`, `status --json`, and `usage --json` provide structured output. Use `list --no-usage` to print the roster alone.

Quota requests use the official `agy usage --json` command. The dashboard and Watch show saved readings while opening, start a fresh check for the active account first, and update each row as its response arrives. The CLI and dashboard share cached readings and request pacing. Press `f` in the dashboard or Watch, or use `--refresh` on a quota command, to request new readings before the cache expires. In-flight checks and retry delays still apply. The dashboard observes usage and switching is an explicit action. Google describes permitted use of the unmodified runtime in [section 6 of the Antigravity terms](https://antigravity.google/terms).

On macOS, install the menu bar extra with a uv-managed Python, then run `agyswap menubar` to open the foreground monitor. From a checkout, use `uv tool install --managed-python '.[menubar]'`. To install from Git, use:

```sh
uv tool install --managed-python 'plana-agyswap[menubar] @ git+https://github.com/Plana-Solutions/agy-swap.git@antigravity-profiles'
```

The menu shows usage, lets you pick an account or rotate to the next enabled one, and opens sign-in in Terminal. Choose **Refresh now** to request new quota readings before the cache expires.

## Profiles and sign-ins

Profiles live under `~/.gemini/agy-swap/profiles/`. Keep these directories private. Antigravity manages the sign-in inside each profile. The profile directory flag and file storage setting are absent from Google’s public CLI reference. On Linux, two completed sign-ins with `agy` 1.5.22 showed their own quotas in separate profiles. Antigravity also uses shared settings under `~/.gemini/config/` and the OS config directory, including metadata for plugins and MCP. Live behavior on macOS and Windows remains unverified.

Profile launches omit `GEMINI_API_KEY`, `GOOGLE_API_KEY`, and `AGY_ADC_AUTH` from the `agy` process and its children to select the profile’s Google sign-in.
