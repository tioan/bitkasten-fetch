# services.bitkastenFetch: a daily timer that copies new documents from a
# bitkasten archive into a folder (a paperless consume directory, say).
#
# The token comes from one interactive login as root:
#
#   bitkasten-fetch-admin login
#
# which runs `bitkasten-fetch login` as the service user against its state
# directory. Neither the password nor the second factor is stored, only the
# offline token; the daily run keeps it alive.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  inherit (lib) mkOption types;
  cfg = config.services.bitkastenFetch;
  stateDir = "/var/lib/bitkasten-fetch";
  metricsFile = "${cfg.metrics.directory}/bitkasten-fetch.prom";

  globalArgs = [
    "--state-dir"
    stateDir
  ]
  ++ cfg.extraArgs;

  fetchArgs = [
    "fetch"
    "--target-dir"
    cfg.targetDir
    "--file-mode"
    cfg.fileMode
  ]
  ++ lib.optionals (cfg.metrics.directory != null) [
    "--metrics-file"
    metricsFile
    "--metrics-prefix"
    cfg.metrics.prefix
  ];

  admin = pkgs.writeShellScriptBin "bitkasten-fetch-admin" ''
    # bitkasten-fetch as the service user, against the service's state.
    set -euo pipefail
    if [ "$(id -u)" -ne 0 ]; then
      echo "bitkasten-fetch-admin: run as root (sudo)" >&2
      exit 1
    fi
    exec ${pkgs.util-linux}/bin/runuser -u ${lib.escapeShellArg cfg.user} -- \
      ${lib.getExe cfg.package} ${lib.escapeShellArgs globalArgs} "$@"
  '';
in
{
  options.services.bitkastenFetch = {
    enable = lib.mkEnableOption "the daily download of new documents from a bitkasten archive";

    package = mkOption {
      type = types.package;
      default = pkgs.callPackage ./package.nix { };
      defaultText = lib.literalExpression "bitkasten-fetch, built with the host's pkgs";
      description = "The bitkasten-fetch package.";
    };

    targetDir = mkOption {
      type = types.str;
      example = "/var/lib/paperless/consume";
      description = ''
        Directory new files go to. It has to exist and be writable by the
        service user, usually through `supplementaryGroups`. Files appear
        under their name in bitkasten, written as `<name>.part` first and
        renamed when complete.
      '';
    };

    user = mkOption {
      type = types.str;
      default = "bitkasten-fetch";
      description = "User the service runs as; created when left at the default.";
    };

    group = mkOption {
      type = types.str;
      default = "bitkasten-fetch";
      description = "Primary group of the service user; created when left at the default.";
    };

    supplementaryGroups = mkOption {
      type = types.listOf types.str;
      default = [ ];
      example = [ "paperless" ];
      description = "Extra groups, for writing into `targetDir`.";
    };

    fileMode = mkOption {
      type = types.strMatching "0?[0-7]{3}";
      default = "0640";
      description = "Mode of new files. In a setgid directory they take its group.";
    };

    timerConfig = mkOption {
      type = types.attrsOf types.str;
      default = {
        OnCalendar = "daily";
        RandomizedDelaySec = "1h";
        Persistent = "true";
      };
      description = ''
        When to run. Daily keeps the offline token alive: Keycloak ends an
        offline session that is not used for its idle timeout, which the
        server sets (30 days by default).
      '';
    };

    metrics = {
      directory = mkOption {
        type = types.nullOr types.str;
        default = null;
        example = "/var/lib/prometheus-node-exporter-text-files";
        description = ''
          Directory of node_exporter's textfile collector; the run writes
          `bitkasten-fetch.prom` there. It has to exist and be writable by
          the service user. null: no metrics.
        '';
      };

      prefix = mkOption {
        type = types.str;
        default = "";
        example = "lab_";
        description = "Prefix of the metric names (`<prefix>bitkasten_fetch_*`).";
      };
    };

    extraArgs = mkOption {
      type = types.listOf types.str;
      default = [ ];
      example = [
        "--base-url"
        "https://mein.bitkasten.de"
      ];
      description = "Global arguments for every call, e.g. other endpoints.";
    };
  };

  config = lib.mkIf cfg.enable {
    users.users = lib.mkIf (cfg.user == "bitkasten-fetch") {
      bitkasten-fetch = {
        isSystemUser = true;
        inherit (cfg) group;
        home = stateDir;
      };
    };
    users.groups = lib.mkIf (cfg.group == "bitkasten-fetch") { bitkasten-fetch = { }; };

    environment.systemPackages = [ admin ];

    # Before the first run, so `bitkasten-fetch-admin login` has its place.
    systemd.tmpfiles.settings."10-bitkasten-fetch".${stateDir}.d = {
      inherit (cfg) user group;
      mode = "0700";
    };

    systemd.services.bitkasten-fetch = {
      description = "Fetch new documents from bitkasten";
      wants = [ "network-online.target" ];
      after = [ "network-online.target" ];
      serviceConfig = {
        Type = "oneshot";
        User = cfg.user;
        Group = cfg.group;
        SupplementaryGroups = cfg.supplementaryGroups;
        ExecStart = "${lib.getExe cfg.package} ${lib.escapeShellArgs (globalArgs ++ fetchArgs)}";
        StateDirectory = "bitkasten-fetch";
        StateDirectoryMode = "0700";
        ReadWritePaths = [
          cfg.targetDir
        ]
        ++ lib.optional (cfg.metrics.directory != null) "-${cfg.metrics.directory}";
        # The tool sets the modes of what it writes itself.
        UMask = "0077";

        CapabilityBoundingSet = "";
        NoNewPrivileges = true;
        PrivateTmp = true;
        PrivateDevices = true;
        ProtectSystem = "strict";
        ProtectHome = true;
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectKernelLogs = true;
        ProtectControlGroups = true;
        ProtectClock = true;
        ProtectHostname = true;
        ProtectProc = "invisible";
        ProcSubset = "pid";
        RestrictAddressFamilies = [
          "AF_INET"
          "AF_INET6"
          "AF_UNIX"
        ];
        RestrictNamespaces = true;
        RestrictRealtime = true;
        RestrictSUIDSGID = true;
        LockPersonality = true;
        MemoryDenyWriteExecute = true;
        SystemCallArchitectures = "native";
        SystemCallFilter = [
          "@system-service"
          "~@privileged @resources"
        ];
      };
    };

    systemd.timers.bitkasten-fetch = {
      wantedBy = [ "timers.target" ];
      inherit (cfg) timerConfig;
    };
  };
}
