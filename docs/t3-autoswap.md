# Switching T3's Antigravity account automatically

`contrib/t3-agy-autoswap` connects agyswap to [T3 Code](https://t3.codes). When the Google account that T3's Antigravity provider uses runs out of quota, the script moves T3 to the agyswap account with the most quota left. It also restarts the thread that failed and sends its last message again. The script's docstring has the details. It needs only Python 3.9+ and `agyswap`, and runs on macOS and Linux.

There is no polling. Antigravity runs the script as a hook when each turn starts and stops, and the script checks quota only after a turn.

## Install

1. Put the script on the machine:

   ```sh
   install -m 755 contrib/t3-agy-autoswap ~/.local/bin/t3-agy-autoswap
   ```

2. In T3's `settings.json`, set `AGY_CLI_FORCE_FILE_TOKEN_STORAGE` to `"1"` under `providerInstances.antigravity.environment`, then restart T3. Without this setting, Antigravity signs in from the keyring and ignores the token file that the script writes. Threads that were open before the restart keep failing with "sign-in or sign-out is in progress" until T3 restarts.

3. Add the hooks to every Antigravity instance: `t3-agy-autoswap install-hooks`. To add them again whenever T3 creates an instance, install a watcher:
   - macOS: copy `contrib/launchd/com.plana.t3-agy-autoswap.plist` to `~/Library/LaunchAgents/`, change `$HOME` to your home directory and the watched path to your T3 userdata, then run `launchctl load` on it.
   - Linux: copy `contrib/systemd/*` to `~/.config/systemd/user/`, then run `systemctl --user enable --now t3-agy-autoswap-hooks.path`.

4. Check the setup with `t3-agy-autoswap status`.

The script looks for T3's data in `~/.t3-cloud/userdata` and `~/.t3/userdata`; use `--home` to point it elsewhere. Accounts come from agyswap, so an account added with `agyswap` is used from the next switch on. Accounts are per machine: add each account on every machine that runs T3.

## Limits

- The turn that hits the quota error still fails. The script then sends that message again.
- Each thread gets at most one resend every 15 minutes.
- When every account is empty, nothing can be switched.
