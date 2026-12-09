# services.bitkastenFetch: one daily timer per bitkasten account that copies
# new documents from its archive into a folder (a paperless consume
# directory, say).
#
# Each instance has its own state directory /var/lib/bitkasten-fetch/<name>
# with its own token. The token comes from one interactive login as root:
#
#   bitkasten-fetch-admin <name> login
#
# which runs `bitkasten-fetch login` as the service user against that state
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
  stateRoot = "/var/lib/bitkasten-fetch";
  stateDir = name: "${stateRoot}/${name}";
  unitName = name: "bitkasten-fetch-${name}";
  metricsFile = name: "${cfg.metrics.directory}/bitkasten-fetch-${name}.prom";

  globalArgs =
    name: inst:
    [
      "--state-dir"
      (stateDir name)
    ]
    ++ inst.extraArgs;

  fetchArgs =
    name: inst:
    [
      "fetch"
      "--target-dir"
      inst.targetDir
      "--file-mode"
      inst.fileMode
    ]
    ++ lib.optionals (cfg.metrics.directory != null) [
      "--metrics-file"
      (metricsFile name)
      "--metrics-prefix"
      cfg.metrics.prefix
      "--metrics-label"
      "account=${name}"
    ];

  # name -> the command line for that instance, as the service user.
  adminCases = lib.concatStrings (
    lib.mapAttrsToList (name: inst: ''
      ${lib.escapeShellArg name})
        exec ${pkgs.util-linux}/bin/runuser -u ${lib.escapeShellArg inst.user} -- \
          ${lib.getExe cfg.package} ${lib.escapeShellArgs (globalArgs name inst)} "$@" ;;
    '') cfg.instances
  );

  admin = pkgs.writeShellScriptBin "bitkasten-fetch-admin" ''
    # bitkasten-fetch for one instance, as its service user, against its state.
    set -euo pipefail
    instances=${lib.escapeShellArg (lib.concatStringsSep " " (lib.attrNames cfg.instances))}
    if [ "$(id -u)" -ne 0 ]; then
      echo "bitkasten-fetch-admin: run as root (sudo)" >&2
      exit 1
    fi
    if [ $# -lt 1 ]; then
      echo "usage: bitkasten-fetch-admin <instance> <command> [options]  (instances: $instances)" >&2
      exit 1
    fi
    instance=$1
    shift
    case $instance in
    ${adminCases}
    *)
      echo "bitkasten-fetch-admin: no instance '$instance' (instances: $instances)" >&2
      exit 1 ;;
    esac
  '';

  instanceType = types.submodule (
    { name, ... }:
    {
      options = {
        targetDir = mkOption {
          type = types.str;
          example = "/var/lib/paperless/consume/alice";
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
          description = ''
            User the instance runs as; `bitkasten-fetch` is created when any
            instance uses it. Instances may share it: each keeps its token in
            its own directory `/var/lib/bitkasten-fetch/${name}`.
          '';
        };

        group = mkOption {
          type = types.str;
          default = "bitkasten-fetch";
          description = "Primary group of the service user; `bitkasten-fetch` is created when any instance uses it.";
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
    }
  );

  removed =
    opt:
    lib.mkRemovedOptionModule [ "services" "bitkastenFetch" opt ] ''
      bitkasten-fetch 0.2.0 runs one instance per account: move the settings to
      services.bitkastenFetch.instances.<name> and the state of the old
      service from /var/lib/bitkasten-fetch into /var/lib/bitkasten-fetch/<name>
      (README, "Upgrading from 0.1").
    '';
in
{
  imports = map removed [
    "enable"
    "targetDir"
    "user"
    "group"
    "supplementaryGroups"
    "fileMode"
    "timerConfig"
    "extraArgs"
  ];

  options.services.bitkastenFetch = {
    package = mkOption {
      type = types.package;
      default = pkgs.callPackage ./package.nix { };
      defaultText = lib.literalExpression "bitkasten-fetch, built with the host's pkgs";
      description = "The bitkasten-fetch package.";
    };

    instances = mkOption {
      type = types.attrsOf instanceType;
      default = { };
      example = lib.literalExpression ''
        {
          alice = {
            targetDir = "/var/lib/paperless/consume/alice";
            supplementaryGroups = [ "paperless" ];
          };
        }
      '';
      description = ''
        One instance per bitkasten account, each with the units
        `bitkasten-fetch-<name>.{service,timer}`, its own token and state in
        `/var/lib/bitkasten-fetch/<name>`, and `account="<name>"` on its
        metrics.
      '';
    };

    metrics = {
      directory = mkOption {
        type = types.nullOr types.str;
        default = null;
        example = "/var/lib/prometheus-node-exporter-text-files";
        description = ''
          Directory of node_exporter's textfile collector; each instance
          writes `bitkasten-fetch-<name>.prom` there. It has to exist and be
          writable by the service users. null: no metrics.
        '';
      };

      prefix = mkOption {
        type = types.str;
        default = "";
        example = "lab_";
        description = "Prefix of the metric names (`<prefix>bitkasten_fetch_*`).";
      };
    };
  };

  config = lib.mkIf (cfg.instances != { }) {
    assertions = lib.mapAttrsToList (name: _: {
      assertion = builtins.match "[a-z0-9][a-z0-9_-]*" name != null;
      message = "services.bitkastenFetch.instances.${name}: names are lower case letters, digits, - and _ (they name units and directories).";
    }) cfg.instances;

    users.users = lib.mkIf (lib.any (i: i.user == "bitkasten-fetch") (lib.attrValues cfg.instances)) {
      bitkasten-fetch = {
        isSystemUser = true;
        group = "bitkasten-fetch";
        home = stateRoot;
      };
    };
    users.groups = lib.mkIf (lib.any (i: i.group == "bitkasten-fetch") (lib.attrValues cfg.instances)) {
      bitkasten-fetch = { };
    };

    environment.systemPackages = [ admin ];

    # Before the first run, so `bitkasten-fetch-admin <name> login` has its
    # place. The root is only a parent: each instance's directory is its own.
    systemd.tmpfiles.settings."10-bitkasten-fetch" = {
      ${stateRoot}.d = {
        user = "root";
        group = "root";
        mode = "0755";
      };
    }
    // lib.mapAttrs' (
      name: inst:
      lib.nameValuePair (stateDir name) {
        d = {
          inherit (inst) user group;
          mode = "0700";
        };
      }
    ) cfg.instances;

    systemd.services = lib.mapAttrs' (
      name: inst:
      lib.nameValuePair (unitName name) {
        description = "Fetch new documents from bitkasten (${name})";
        wants = [ "network-online.target" ];
        after = [ "network-online.target" ];
        serviceConfig = {
          Type = "oneshot";
          User = inst.user;
          Group = inst.group;
          SupplementaryGroups = inst.supplementaryGroups;
          ExecStart = "${lib.getExe cfg.package} ${
            lib.escapeShellArgs (globalArgs name inst ++ fetchArgs name inst)
          }";
          StateDirectory = "bitkasten-fetch/${name}";
          StateDirectoryMode = "0700";
          ReadWritePaths = [
            inst.targetDir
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
      }
    ) cfg.instances;

    systemd.timers = lib.mapAttrs' (
      name: inst:
      lib.nameValuePair (unitName name) {
        wantedBy = [ "timers.target" ];
        inherit (inst) timerConfig;
      }
    ) cfg.instances;
  };
}
