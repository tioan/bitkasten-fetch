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
| `fetch --metrics-file`, `--metrics-prefix` | Prometheus textfile metrics |
| `fetch --file-mode` | Mode of new files (default `0640`) |

Exit codes: `0` done, `1` error, `2` a new login is needed.

Install with `pip install .`, `uv tool install .` or Nix (`nix run github:tioan/bitkasten-fetch -- --help`). Requires Python 3.11 or newer.

## NixOS module

```nix
{
  inputs.bitkasten-fetch.url = "github:tioan/bitkasten-fetch/v0.1.0";
  inputs.bitkasten-fetch.inputs.nixpkgs.follows = "nixpkgs";
  # in a host's modules: bitkasten-fetch.nixosModules.default
}
```

```nix
{
  services.bitkastenFetch = {
    enable = true;
    targetDir = "/var/lib/paperless/consume";
    supplementaryGroups = [ "paperless" ];
    # optional: node_exporter's textfile collector
    metrics.directory = "/var/lib/prometheus-node-exporter-text-files";
  };
}
```

Then log in once as root – this runs `bitkasten-fetch login` as the service user against its state directory `/var/lib/bitkasten-fetch`:

```console
# bitkasten-fetch-admin login
```

The service runs daily (`timerConfig`) in a tight sandbox: its own system user, no capabilities, a read-only system except its state directory, `targetDir` and the metrics directory. `targetDir` must exist and be writable through one of `supplementaryGroups`; in a setgid directory new files take its group.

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
  expr: bitkasten_fetch_auth_ok == 0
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

- Einmal `bitkasten-fetch login` (auf NixOS als root: `bitkasten-fetch-admin login`): Benutzername, Passwort und ggf. TOTP-Code. Gespeichert wird nur das Offline-Token, nie Passwort oder zweiter Faktor.
- Täglich `bitkasten-fetch fetch`: erneuert das Token, lädt alle noch nicht geholten Dateien aus allen Archivordnern.
- Endet die Sitzung (Exit-Code 2, Metrik `bitkasten_fetch_auth_ok` = 0), neu einloggen.

## License

MIT
