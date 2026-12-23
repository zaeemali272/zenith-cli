# Contributing to zenith-cli

Thanks for helping. Small, focused pull requests are easiest to review and merge.

## Before you start

- Search existing [issues](https://github.com/zaeemali272/zenith-cli/issues) and
  [pull requests](https://github.com/zaeemali272/zenith-cli/pulls) first.
- For anything larger than a small fix, open an issue first so we can agree on
  the approach before you spend time on it.
- Look for issues labelled `good first issue` if you are new here.

## Development setup

Python 3.11+. Use a virtual environment or pipx; do not install into the
system Python:

```bash
git clone https://github.com/zaeemali272/zenith-cli.git
cd zenith-cli
python3 -m venv .venv && . .venv/bin/activate
pip install -e .
zenith --help
```

On NixOS, `nix build .#zenith-cli` builds the package the same way CI does.

## Making a change

1. Fork the repo and create a branch from `main`
   (for example `fix/wallpaper-picker` or `feat/new-widget`).
2. Keep the change scoped to one thing. Match the existing style of the files
   you touch; do not reformat unrelated code.
3. Do not commit personal machine details (hostnames, usernames, tokens,
   absolute home paths) or generated files.
4. Run the checks below and note the result in your pull request.
5. Open a pull request against `main` and fill in the template. Screenshots or
   a short recording help a lot for visual changes.

## Checks

```bash
python3 -m compileall src
ruff check src          # line length 120, see pyproject.toml
zenith --help
```

There is no test suite yet; adding one for a command you change is welcome.

CI runs on every pull request. If CI fails for a reason unrelated to your
change, say so in the PR instead of force-pushing repeatedly.

## Repository layout

- `src/zenith/` — Python package (`zenith` entry point)
- `bin/zenith` — direct launcher script
- `completions/` — fish completions; update these when commands or flags change
- `flake.nix`, `default.nix` — Nix packaging

## Reporting bugs

Use the bug report template and include your distro, versions, steps to
reproduce, and relevant logs. The more exact the reproduction, the faster the fix.

By contributing, you agree that your contributions are licensed under the
same license as this repository (see `LICENSE`).
