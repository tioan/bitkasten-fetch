# bitkasten-fetch

Copies new documents from a [bitkasten](https://bitkasten.de) archive into a folder – for example payslips into the consume directory of [paperless-ngx](https://docs.paperless-ngx.com). A command-line tool (Python, standard library only) and a NixOS module with a daily timer.

> **Unofficial.** This project is not affiliated with or endorsed by bitkasten GmbH. bitkasten offers no API for recipients; the tool uses the same HTTP calls as the web client at mein.bitkasten.de, which may change at any time. Under bitkasten's terms of use, opening or downloading a document counts as its receipt.

Deutsche Kurzfassung: [unten](#deutsch).

## How it works

- **Login, once:** `bitkasten-fetch login` asks for the user name, the password and – if the account has two-factor login – the one-time code. It runs the OAuth authorization code flow (PKCE) of bitkasten's mobile app against bitkasten's Keycloak, filling in Keycloak's own login form, and keeps only the resulting **offline token**. Password and second factor are never stored.
- **Fetch, daily:** `bitkasten-fetch fetch` exchanges the offline token for a short-lived access token (storing the rotated offline token), walks every folder of the archive, and downloads each file it has not fetched before. Files are written as `<name>.part` and renamed when complete, so a consumer never sees half a file. Which files were fetched is recorded by their bitkasten id, so files that a consumer removes are not fetched again.
- **Token lifetime:** the offline token has no fixed expiry, but Keycloak ends an offline session that is idle for longer than the server's "offline session idle" timeout (30 days by Keycloak's default; bitkasten's value is unknown). A daily run keeps it alive. When it ends anyway, `fetch` exits with code 2 and the metric `bitkasten_fetch_auth_ok` drops to 0: log in again.

Only the archive is read (the inbox is not), which is where bitkasten files documents when the account archives automatically.

## Command line

```console
$ bitkasten-fetch login --username jane@example.org
Password:
One-time code: 123456
Logged in; stored a Offline token in /home/jane/.local/state/bitkasten-fetch/refresh-token.

$ bitkasten-fetch fetch --target-dir ~/paperless-consume
INFO 42 files in the archive, 42 new
INFO fetched Payslip_2026-01.pdf
...

$ bitkasten-fetch status
```

| Option | Meaning |
|---|---|
| `--state-dir` | Token and state (default `$XDG_STATE_HOME/bitkasten-fetch`, or `$BITKASTEN_FETCH_STATE_DIR`) |
| `fetch --target-dir` | Where new files go |
| `fetch --dry-run` | List new files only |
| `fetch --mark-fetched` | Record all current files as fetched without downloading (start with an empty folder) |
| `fetch --metrics-file`, `--metrics-prefix`, `--metrics-label k=v` | Prometheus textfile metrics |
| `fetch --file-mode` | Mode of new files (default `0640`) |

Exit codes: `0` done, `1` error, `2` a new login is needed.

Install with `pip install .`, `uv tool install .` or Nix (`nix run github:tioan/bitkasten-fetch -- --help`). Requires Python 3.11 or newer.

## NixOS module

```nix
{
  inputs.bitkasten-fetch.url = "github:tioan/bitkasten-fetch/v0.2.0";
  inputs.bitkasten-fetch.inputs.nixpkgs.follows = "nixpkgs";
  # in a host's modules: bitkasten-fetch.nixosModules.default
}
```

One instance per bitkasten account:

```nix
{
  services.bitkastenFetch = {
    instances.alice = {
      targetDir = "/var/lib/paperless/consume/alice";
      supplementaryGroups = [ "paperless" ];
    };
    instances.bob = {
      targetDir = "/var/lib/paperless/consume/bob";
      supplementaryGroups = [ "paperless" ];
    };
    # optional: node_exporter's textfile collector
    metrics.directory = "/var/lib/prometheus-node-exporter-text-files";
  };
}
```

Then log in once per instance as root – this runs `bitkasten-fetch login` as the service user against the instance's state directory `/var/lib/bitkasten-fetch/<name>`:

```console
# bitkasten-fetch-admin alice login
# bitkasten-fetch-admin bob status
```

Each instance has its own units `bitkasten-fetch-<name>.service` and `.timer`, runs daily (`timerConfig`) in a tight sandbox: a system user (`bitkasten-fetch`, shared unless `user` says otherwise), no capabilities, a read-only system except its state directory, `targetDir` and the metrics directory. `targetDir` must exist and be writable through one of `supplementaryGroups`; in a setgid directory new files take its group.

### Upgrading from 0.1

0.1 had a single service (`services.bitkastenFetch.enable`, state in `/var/lib/bitkasten-fetch`); evaluating such a configuration with 0.2 fails with a pointer here. Move the settings to `instances.<name>`, then, after the switch, move the old state into the instance's directory so the token and the list of fetched files carry over:

```console
# systemctl stop bitkasten-fetch-<name>.timer
# mv /var/lib/bitkasten-fetch/{refresh-token,state.json,lock} /var/lib/bitkasten-fetch/<name>/
# systemctl start bitkasten-fetch-<name>.timer
```

The metrics file is now `bitkasten-fetch-<name>.prom` and every metric carries `account="<name>"`; remove the old `bitkasten-fetch.prom`.

### Metrics

| Metric | Meaning |
|---|---|
| `bitkasten_fetch_last_run_ok` | 1 if the last run completed |
| `bitkasten_fetch_auth_ok` | 0 if a new login is needed |
| `bitkasten_fetch_last_success_timestamp_seconds` | last completed run |
| `bitkasten_fetch_login_timestamp_seconds` | the interactive login the token comes from |
| `bitkasten_fetch_offline_token` | 1 if the stored token is an offline token |
| `bitkasten_fetch_documents` | files in the archive |
| `bitkasten_fetch_downloaded`, `_total` | files downloaded by the last run, since the start |

Example alert rules:

```yaml
- alert: BitkastenLoginNeeded
  expr: bitkasten_fetch_auth_ok == 0          # per account
- alert: BitkastenFetchStale
  expr: time() - bitkasten_fetch_last_success_timestamp_seconds > 3 * 86400
```

## Development

```console
$ PYTHONPATH=src python3 -m unittest discover -s tests   # against tests/mock_bitkasten.py
$ nix flake check                                        # package, unit tests, NixOS VM test
```

`tests/mock_bitkasten.py` stands in for Keycloak and the archive API, with made-up data only.

## Deutsch

Inoffizielles Werkzeug, das neue Dokumente aus einem bitkasten-Archiv in einen Ordner kopiert, z. B. Gehaltsabrechnungen in den Eingangsordner von paperless-ngx. Nicht mit der bitkasten GmbH verbunden; es nutzt dieselben Aufrufe wie der Web-Client und kann jederzeit brechen. Laut Nutzungsbedingungen gilt das Herunterladen als Zugang des Dokuments.

- Einmal `bitkasten-fetch login` (auf NixOS als root, je Konto: `bitkasten-fetch-admin <name> login`): Benutzername, Passwort und ggf. TOTP-Code. Gespeichert wird nur das Offline-Token, nie Passwort oder zweiter Faktor.
- Täglich `bitkasten-fetch fetch`: erneuert das Token, lädt alle noch nicht geholten Dateien aus allen Archivordnern.
- Endet die Sitzung (Exit-Code 2, Metrik `bitkasten_fetch_auth_ok` = 0), neu einloggen.
- Das NixOS-Modul kennt mehrere Konten (`services.bitkastenFetch.instances.<name>`), jedes mit eigenem Token, eigenem Zielordner und dem Label `account="<name>"` an den Metriken. Umstieg von 0.1: siehe „Upgrading from 0.1“.

## License

MIT
