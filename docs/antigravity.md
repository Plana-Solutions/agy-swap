# Antigravity CLI accounts

`agyswap` launches the [Google Antigravity CLI](https://antigravity.google/docs/cli/overview) with a separate local profile for each Google sign-in. Install `agy` 1.5.22 or newer and make it available on `PATH`. Set `AGY_SWAP_AGY` to an absolute executable path if you have a separate installation.

```bash
agyswap login work
agyswap login personal
agyswap use work
agyswap run
agyswap run --profile personal -- -p "Review the changes in this directory"
agyswap usage work
agyswap list --json
```

Complete each sign-in in Antigravity, then quit `agy`. The first profile becomes the default. `use` changes the default for later `run` and `usage` commands. Each running session keeps the profile it started with.

The official `agy usage --json` command reads each account's quota. `agyswap` displays the result and reuses successful readings for up to one minute. Use `--refresh` for a fresh reading or `list --no-usage` to show saved profiles without checking quota. Account selection is manual. Google describes permitted use of the unmodified runtime in [section 6 of the Antigravity terms](https://antigravity.google/terms).

Profiles live under `~/.gemini/agy-swap/profiles/`. Keep these directories private. `agyswap` uses Antigravity's profile directory flag and file storage mode, which are absent from Google's public CLI reference. On Linux, signed-out `agy` 1.5.22 looked for the sign-in file in the selected profile and accessed shared settings under `~/.gemini/config/` and the OS config directory. Those shared settings include metadata used by plugins and MCP. Completed two-account sign-in and quota checks still need verification.

Profile launches omit `GEMINI_API_KEY`, `GOOGLE_API_KEY`, and `AGY_ADC_AUTH` from the `agy` process and its child processes so that `agy` can use the profile's Google sign-in. `agyswap remove NAME` deletes the local profile and its cached reading. Close sessions for that profile and let any quota checks finish before removing it.
