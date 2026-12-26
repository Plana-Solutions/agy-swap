# agyswap architecture

`agyswap` manages multiple Antigravity CLI profiles. The user chooses an account, and the wrapper launches the official `agy` in that profile. Antigravity owns sign-in, session credentials, and quota queries. The [account guide](antigravity.md) describes the commands and storage from the user's perspective.

## Modules

- `agy_swap.cli` parses commands and formats JSON. `agy_swap.views` renders the CLI account list and status. `agy_swap.tui` supplies the account actions and menus for the shared Textual screens.
- `agy_swap.accounts` owns numbered slots, aliases, directory bindings, and selection. Slot numbers and labels can change while a profile keeps its local identity. During sign-in, `agy_swap._email_capture` saves the email from Antigravity's session status line, then `accounts` attaches it to the same profile if the sign-in attempt is still current.
- `agy_swap.profiles` owns profile paths, the official CLI arguments and environment, and quota collection. It reads quota through `agy usage --json` and lets `UsageStore` govern rechecks, retry delays, and in-flight requests.
- `agy_swap.collection` converts provider quota into `AccountsSnapshot` for the text dashboard and macOS menu bar. Their routine snapshots read saved quota. The text dashboard publishes updated snapshots as each requested quota check completes. Snapshot identity carries the profile instance and sign-in revision so an open monitor drops obsolete quota.
- `agy_swap._core` holds private primitives inherited from claude-swap, including atomic writes, locks, directory mappings, usage rows, the usage store, and the two dashboard surfaces. The standalone distribution and executable entry point are `plana-agyswap` and `agyswap`.

## State and locks

State lives under `~/.gemini/agy-swap/`. `state.json` holds slot metadata, selection, and profile identity. `mappings.json` binds paths to profile instances. `cache/usage.json` holds the results and scheduling metadata. `settings.json` holds display preferences. Each directory in `profiles/` belongs to Antigravity.

A profile mutation takes the state lock before the usage-store lock. A collector takes a quota lease while the profile identity is current, releases both locks before starting `agy`, then records the result locally. Re-login invalidates the displayed quota and fences any old result. A directory binding or dashboard action continues to refer to its original profile as account slots move.

Shell and UI code never opens credential files. Profile removal acts on the captured instance after confirmation and refuses removal during a quota check.

## Tests

Run `uv sync --locked` and `uv run pytest`. The suite covers the agyswap product and the retained private primitives. A temporary home and the real-store guard fence off actual account data. Production code keeps Textual and optional macOS GUI imports behind their launch commands.
