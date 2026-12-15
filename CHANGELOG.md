# Changelog

## v0.2.1 – 2026-12-12

The default state directory ignores a relative `XDG_STATE_HOME`.

- An unset, empty or relative `XDG_STATE_HOME` now falls back to `~/.local/state`, as the XDG Base Directory specification says. Before, a relative value was used as it was. `BITKASTEN_FETCH_STATE_DIR` still wins.

## v0.2.0 – 2026-12-09

One instance per bitkasten account.

- The NixOS module takes `services.bitkastenFetch.instances.<name>`: units `bitkasten-fetch-<name>`, state in `/var/lib/bitkasten-fetch/<name>`, `bitkasten-fetch-admin <name> ...`, metrics in `bitkasten-fetch-<name>.prom` with `account="<name>"`.
- Breaking: the 0.1 options are removed, with a pointer to the upgrade notes in the README.
- New CLI option `fetch --metrics-label KEY=VALUE`.
- The VM test runs two instances and checks that a refused token stops only one.

## v0.1.0 – 2026-12-09

First release: fetch new documents from a bitkasten archive.

- `bitkasten-fetch login` stores an offline token; `fetch` downloads each file not fetched before into a target folder, written as `<name>.part` and renamed when complete.
- A NixOS module with a daily timer and Prometheus textfile metrics.
