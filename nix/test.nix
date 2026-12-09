# The module on a VM against tests/mock_bitkasten.py: first run, a run with
# nothing new, a refused token (exit 2, auth_ok 0) and a new login through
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
        "/var/lib/inbox".d = {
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

      services.bitkastenFetch = {
        enable = true;
        targetDir = "/var/lib/inbox";
        supplementaryGroups = [ "inbox" ];
        metrics = {
          directory = "/var/lib/metrics";
          prefix = "t_";
        };
        extraArgs = [
          "--base-url"
          "http://127.0.0.1:8080"
          "--issuer"
          "http://127.0.0.1:8080/realms/bitkasten"
        ];
      };
    };

  testScript = ''
    def metric(name):
        return machine.succeed(
            f"sed -n 's/^t_bitkasten_fetch_{name} //p' /var/lib/metrics/bitkasten-fetch.prom"
        ).strip()

    machine.wait_for_unit("multi-user.target")
    machine.wait_for_open_port(8080)
    machine.succeed("systemctl list-timers bitkasten-fetch.timer | grep -q bitkasten-fetch")

    with subtest("no token yet: exit 2, auth_ok 0"):
        machine.fail("systemctl start bitkasten-fetch.service")
        assert metric("auth_ok") == "0"

    with subtest("first run fetches every file"):
        machine.succeed("echo seed | runuser -u bitkasten-fetch -- tee /var/lib/bitkasten-fetch/refresh-token >/dev/null")
        machine.succeed("systemctl start bitkasten-fetch.service")
        files = machine.succeed("ls /var/lib/inbox").split()
        assert sorted(files) == ["Payslip_2025-12.pdf", "Payslip_2026-01.pdf", "Payslip_2026-02.pdf"], files
        machine.succeed("stat -c '%a %G' /var/lib/inbox/Payslip_2026-01.pdf | grep -qx '640 inbox'")
        machine.succeed("head -c5 /var/lib/inbox/Payslip_2026-01.pdf | grep -q PDF")
        machine.succeed("stat -c %a /var/lib/bitkasten-fetch/refresh-token | grep -qx 600")
        machine.fail("grep -qx seed /var/lib/bitkasten-fetch/refresh-token")  # rotated
        assert metric("downloaded") == "3"
        assert metric("auth_ok") == "1"

    with subtest("files consumed elsewhere are not fetched again"):
        machine.succeed("rm /var/lib/inbox/*")
        machine.succeed("systemctl start bitkasten-fetch.service")
        assert machine.succeed("ls /var/lib/inbox").strip() == ""
        assert metric("downloaded") == "0"
        assert metric("downloaded_total") == "3"

    with subtest("refused token: exit 2, then a new login"):
        machine.succeed("systemctl restart mock-bitkasten.service")
        machine.wait_for_open_port(8080)
        machine.fail("systemctl start bitkasten-fetch.service")
        assert metric("auth_ok") == "0"
        machine.succeed("printf 'correct horse\\n123456\\n' | bitkasten-fetch-admin login --stdin --username alice")
        machine.succeed("systemctl start bitkasten-fetch.service")
        assert metric("auth_ok") == "1"
        assert metric("offline_token") == "1"
        machine.succeed("bitkasten-fetch-admin status | grep -q 'token: *Offline'")
  '';
}
