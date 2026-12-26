# agyswap

Manage multiple Google Antigravity CLI accounts, see their quota at a glance, and pick a profile for each terminal session. The dashboard, live watch, and macOS menu bar share the same account and quota views.

## Install

Install `uv` and [Antigravity CLI](https://antigravity.google/docs/overview?tab=cli) 1.5.22 or newer. Install the current build from the development branch:

```sh
uv tool install 'git+https://github.com/Plana-Solutions/agy-swap.git@antigravity-profiles'
```

The distribution is `plana-agyswap`, and the installed command is `agyswap`. For installation with the optional macOS menu bar and other setup details, see the [account guide](docs/antigravity.md).

If an earlier fork build replaced your `cswap` installation, reinstall your preferred upstream `claude-swap` version before installing this build. Existing `agyswap` profiles carry over.

## Get started

```sh
agyswap login --alias work
agyswap login --alias personal
agyswap list
agyswap switch work
agyswap run
agyswap watch
```

Choose Google OAuth during each sign-in and quit `agy` when done. Run `agyswap` by itself for the keyboard-driven dashboard. Account selection is manual, and quota comes from the official `agy usage --json` command.

See the [account guide](docs/antigravity.md) for directory mappings, numbered slots, sessions, and quota. To switch T3 Code's Antigravity account automatically, see [T3 auto-switch](docs/t3-autoswap.md). For development, see [Contributing](CONTRIBUTING.md) and [Architecture](docs/architecture.md).

## Credits

Based on [claude-swap](https://github.com/realiti4/claude-swap) by Onur Cetinkol. The fork uses the [MIT license](LICENSE).
