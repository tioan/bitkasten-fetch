# The module on a VM against tests/mock_bitkasten.py with two instances:
# first run, a run with nothing new, a refused token on one instance only
# (exit 2, auth_ok 0, the other carries on) and a new login through
# bitkasten-fetch-admin.
{ pkgs, module }:

pkgs.testers.runNixOSTest {
  name = "bitkasten-fetch";

  nodes.machine =
    { pkgs, ... }:
    {
      imports = [ module ];

      systemd.services.mock-bitkasten = {
        wantedBy = [ "multi-user.target" ];
        serviceConfig = {
          ExecStart = "${pkgs.python3}/bin/python3 ${../tests/mock_bitkasten.py} --port 8080 --seed-refresh-token seed";
          DynamicUser = true;
        };
      };

      users.groups.inbox = { };
      systemd.tmpfiles.settings."10-test" = {
        # Like paperless' consume directory: setgid, group-writable.
        "/var/lib/inbox/alice".d = {
          user = "root";
          group = "inbox";
          mode = "2770";
        };
        "/var/lib/inbox/bob".d = {
          user = "root";
          group = "inbox";
          mode = "2770";
        };
        "/var/lib/metrics".d = {
          user = "bitkasten-fetch";
          group = "bitkasten-fetch";
          mode = "0755";
        };
      };

      services.bitkastenFetch =
        let
          instance = name: {
            targetDir = "/var/lib/inbox/${name}";
            supplementaryGroups = [ "inbox" ];
            extraArgs = [
              "--base-url"
              "http://127.0.0.1:8080"
              "--issuer"
              "http://127.0.0.1:8080/realms/bitkasten"
            ];
          };
        in
        {
          # Both log in as the mock's one user; what matters is that they
          # keep separate tokens, state and files.
          instances.alice = instance "alice";
          instances.bob = instance "bob";
          metrics = {
            directory = "/var/lib/metrics";
            prefix = "t_";
          };
        };
    };

  testScript = ''
    def metric(instance, name):
        return machine.succeed(
            f"sed -n 's/^t_bitkasten_fetch_{name}{{account=\"{instance}\"}} //p' /var/lib/metrics/bitkasten-fetch-{instance}.prom"
        ).strip()

    def files(instance):
        return sorted(machine.succeed(f"ls /var/lib/inbox/{instance}").split())

    payslips = ["Payslip_2025-12.pdf", "Payslip_2026-01.pdf", "Payslip_2026-02.pdf"]

    machine.wait_for_unit("multi-user.target")
    machine.wait_for_open_port(8080)
    machine.succeed("systemctl list-timers bitkasten-fetch-alice.timer | grep -q bitkasten-fetch-alice")
    machine.succeed("systemctl list-timers bitkasten-fetch-bob.timer | grep -q bitkasten-fetch-bob")
    machine.succeed("stat -c '%a %U' /var/lib/bitkasten-fetch | grep -qx '755 root'")
    machine.succeed("stat -c '%a %U' /var/lib/bitkasten-fetch/alice | grep -qx '700 bitkasten-fetch'")

    with subtest("no token yet: exit 2, auth_ok 0"):
        machine.fail("systemctl start bitkasten-fetch-alice.service")
        assert metric("alice", "auth_ok") == "0"

    with subtest("first run fetches every file, per instance"):
        for i in ["alice", "bob"]:
            machine.succeed(f"printf 'correct horse\\n123456\\n' | bitkasten-fetch-admin {i} login --stdin --username alice")
            machine.succeed(f"systemctl start bitkasten-fetch-{i}.service")
            assert files(i) == payslips, files(i)
            assert metric(i, "downloaded") == "3"
            assert metric(i, "auth_ok") == "1"
            machine.succeed(f"stat -c %a /var/lib/bitkasten-fetch/{i}/refresh-token | grep -qx 600")
        machine.succeed("stat -c '%a %G' /var/lib/inbox/alice/Payslip_2026-01.pdf | grep -qx '640 inbox'")
        machine.succeed("head -c5 /var/lib/inbox/bob/Payslip_2026-01.pdf | grep -q PDF")
        machine.fail("cmp -s /var/lib/bitkasten-fetch/alice/refresh-token /var/lib/bitkasten-fetch/bob/refresh-token")

    with subtest("files consumed elsewhere are not fetched again"):
        machine.succeed("rm /var/lib/inbox/alice/*")
        machine.succeed("systemctl start bitkasten-fetch-alice.service")
        assert files("alice") == []
        assert metric("alice", "downloaded") == "0"
        assert metric("alice", "downloaded_total") == "3"

    with subtest("a refused token stops one instance only"):
        machine.succeed("echo revoked | runuser -u bitkasten-fetch -- tee /var/lib/bitkasten-fetch/bob/refresh-token >/dev/null")
        machine.fail("systemctl start bitkasten-fetch-bob.service")
        assert metric("bob", "auth_ok") == "0"
        machine.succeed("systemctl start bitkasten-fetch-alice.service")
        assert metric("alice", "auth_ok") == "1"
        machine.succeed("printf 'correct horse\\n123456\\n' | bitkasten-fetch-admin bob login --stdin --username alice")
        machine.succeed("systemctl start bitkasten-fetch-bob.service")
        assert metric("bob", "auth_ok") == "1"
        assert metric("bob", "offline_token") == "1"
        machine.succeed("bitkasten-fetch-admin bob status | grep -q 'token: *Offline'")

    with subtest("admin wrapper refuses an unknown instance"):
        out = machine.fail("bitkasten-fetch-admin carol status 2>&1")
        assert "instances: alice bob" in out, out
  '';
}
