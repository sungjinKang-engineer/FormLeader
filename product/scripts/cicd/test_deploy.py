import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import Mock
import urllib.error

from deploy import ARCHIVE_NAME, Deployer, digest, unpack, verify_bundle


REVISION = "a" * 40


def manifest(bundle):
    lines = [digest(path) + "  ./" + path.relative_to(bundle).as_posix()
             for path in sorted(bundle.rglob("*")) if path.is_file() and path.name != "SHA256SUMS"]
    (bundle / "SHA256SUMS").write_text("\n".join(lines) + "\n")


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="docsquare-deploy-test-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.root = self.base / "runtime"
        self.root.mkdir()
        for name, content in ((".env", "DB_PASSWORD=unchanged-secret"), ("compose.yaml", "original-compose"),
                              ("compose.ftp.yaml", "original-ftp-config"), ("ROOT.war", "old-war")):
            (self.root / name).write_text(content)
        (self.root / "web").mkdir()
        (self.root / "web/index.html").write_text("old-page")
        (self.root / "web/obsolete.js").write_text("old-script")
        (self.root / "lib").mkdir()
        (self.root / "lib/mariadb-java-client-4.0.0.jar").write_text("old-driver")
        self.data = self.base / "persistent-volumes"
        self.data.mkdir()
        (self.data / "database").write_text("existing-users-and-records")
        (self.data / "documents").write_text("existing-uploaded-documents")
        self.bundle = self.base / "bundle"
        (self.bundle / "web").mkdir(parents=True)
        (self.bundle / "lib").mkdir()
        (self.bundle / "ROOT.war").write_text("new-war")
        (self.bundle / "web/index.html").write_text("new-page")
        (self.bundle / "lib/mariadb-java-client-4.0.0.jar").write_text("new-driver")
        (self.bundle / "REVISION").write_text(REVISION + "\n")
        manifest(self.bundle)
        self.deployer = Deployer({"repository": "owner/repo", "branch": "main", "deploy_root": str(self.root),
                                  "project": "formreader-product", "health_url": "http://127.0.0.1:8088/api/ready",
                                  "state_dir": str(self.base / "state"), "cache_dir": str(self.base / "cache")})
        self.commands = []
        self.vpn_address = "192.168.5.2"
        self.bound_address = self.vpn_address
        self.vpn_available = True
        self.vpn_prefixlen = 24
        self.deployer.run = self.fake_docker
        self.deployer.wait_ready = Mock()

    def fake_docker(self, arguments, timeout=180):
        self.commands.append(arguments)
        if arguments[0] == "ip":
            if "address" in arguments:
                return json.dumps([{"addr_info": [{"local": self.vpn_address, "prefixlen": self.vpn_prefixlen, "scope": "global"}]}] if self.vpn_available else [])
            return json.dumps([{"dev": "formreader-ocr", "prefsrc": self.vpn_address}] if self.vpn_available else [{"dev": "eth0", "prefsrc": "192.168.1.57"}])
        if arguments[:2] == ["docker", "compose"]:
            if arguments[-2] == "-q" and "ps" in arguments:
                return "container-" + arguments[-1]
            return ""
        if arguments[:2] == ["docker", "inspect"]:
            if arguments[3] == "{{json .Config.Env}}":
                return json.dumps(["FTP_ENABLED=true", "FTP_PORT=2121", "FTP_PUBLIC_HOST=" + self.bound_address,
                                   "FORMREADER_INPUT_PUBLIC_URL=http://" + self.bound_address + ":8088"])
            if arguments[3] == "{{json .HostConfig.PortBindings}}":
                return json.dumps({"2121/tcp": [{"HostIp": self.bound_address, "HostPort": "2121"}]})
            if arguments[-1] == "container-nginx":
                mounts = [{"Type": "bind", "Destination": "/opt/formreader/web", "Source": str(self.root / "web")}]
            else:
                mounts = [{"Type": "bind", "Destination": "/usr/local/tomcat/webapps/ROOT.war", "Source": str(self.root / "ROOT.war")},
                          {"Type": "bind", "Destination": "/usr/local/tomcat/lib/mariadb-java-client-4.0.0.jar", "Source": str(self.root / "lib/mariadb-java-client-4.0.0.jar")},
                          {"Type": "volume", "Destination": "/var/lib/formreader", "Name": "existing-documents"}]
            return json.dumps(mounts)
        if arguments[:2] == ["docker", "exec"]:
            return digest(self.root / "ROOT.war") + "  /usr/local/tomcat/webapps/ROOT.war"
        raise AssertionError("Unexpected command: " + str(arguments))

    def assert_data_preserved(self):
        self.assertEqual((self.root / ".env").read_text(), "DB_PASSWORD=unchanged-secret")
        self.assertEqual((self.root / "compose.yaml").read_text(), "original-compose")
        self.assertEqual((self.root / "compose.ftp.yaml").read_text(), "original-ftp-config")
        self.assertEqual((self.data / "database").read_text(), "existing-users-and-records")
        self.assertEqual((self.data / "documents").read_text(), "existing-uploaded-documents")
        for command in self.commands:
            self.assertNotIn("down", command)
            if "up" in command:
                self.assertEqual(command[-2:], ["tomcat", "nginx"])
                self.assertIn("--no-deps", command)

    def test_success_replaces_app_removes_obsolete_assets_and_preserves_data(self):
        self.deployer.deploy(self.bundle, REVISION)
        self.assertEqual((self.root / "ROOT.war").read_text(), "new-war")
        self.assertEqual((self.root / "web/index.html").read_text(), "new-page")
        self.assertFalse((self.root / "web/obsolete.js").exists())
        self.assertEqual(self.deployer.state()["deployed_revision"], REVISION)
        self.assertEqual(len(list((self.root / ".deploy/backups").iterdir())), 1)
        self.assert_data_preserved()

    def test_unhealthy_release_restores_previous_app_and_keeps_data(self):
        self.deployer.wait_ready.side_effect = [RuntimeError("new app not ready"), None]
        with self.assertRaisesRegex(RuntimeError, "new app not ready"):
            self.deployer.deploy(self.bundle, REVISION)
        self.assertEqual((self.root / "ROOT.war").read_text(), "old-war")
        self.assertEqual((self.root / "web/index.html").read_text(), "old-page")
        self.assertTrue((self.root / "web/obsolete.js").exists())
        self.assertEqual((self.root / "lib/mariadb-java-client-4.0.0.jar").read_text(), "old-driver")
        self.assertNotIn("deployed_revision", self.deployer.state())
        self.assert_data_preserved()

    def test_corrupted_or_wrong_revision_package_never_stops_running_app(self):
        (self.bundle / "ROOT.war").write_text("corrupted")
        with self.assertRaisesRegex(RuntimeError, "checksum"):
            self.deployer.deploy(self.bundle, REVISION)
        with self.assertRaisesRegex(RuntimeError, "revision"):
            self.deployer.deploy(self.bundle, "b" * 40)
        self.assertEqual(self.commands, [])
        self.assertEqual((self.root / "ROOT.war").read_text(), "old-war")

    def test_missing_ci_package_keeps_running_app(self):
        self.deployer.latest = Mock(return_value=REVISION)
        self.deployer.download = Mock(side_effect=urllib.error.HTTPError("https://example.invalid", 404, "not built yet", {}, None))
        self.deployer.deploy = Mock()
        self.deployer.update()
        self.deployer.deploy.assert_not_called()
        self.assertFalse(any("stop" in command or "up" in command for command in self.commands))

    def test_previously_failed_revision_is_not_restarted_every_minute(self):
        self.deployer.save_state({"deployed_revision": "b" * 40, "failed_revision": REVISION})
        self.deployer.latest = Mock(return_value=REVISION)
        self.deployer.download = Mock()
        self.deployer.update()
        self.deployer.download.assert_not_called()

    def test_archive_rejects_traversal_and_symbolic_links(self):
        for name, symbolic in (("../outside", False), ("/absolute", False), ("web/escape", True)):
            archive = self.base / "unsafe.tar.gz"
            with tarfile.open(archive, "w:gz") as output:
                member = tarfile.TarInfo(name)
                if symbolic:
                    member.type = tarfile.SYMTYPE
                    member.linkname = "/etc/passwd"
                    output.addfile(member)
                else:
                    member.size = 1
                    output.addfile(member, io.BytesIO(b"x"))
            with self.assertRaisesRegex(RuntimeError, "unsafe"):
                unpack(archive, self.base / "unpacked")
        self.assertFalse((self.base / "outside").exists())

    def test_downloaded_package_is_verified_before_deployment(self):
        self.deployer.latest = Mock(return_value=REVISION)
        archive = self.base / ARCHIVE_NAME
        with tarfile.open(archive, "w:gz") as output:
            output.add(self.bundle, arcname=".")
        def download(url, destination, maximum=None):
            if url.endswith(".sha256"):
                Path(destination).write_text(digest(archive) + "  " + ARCHIVE_NAME + "\n")
            else:
                shutil_source = archive.read_bytes()
                Path(destination).write_bytes(shutil_source)
        self.deployer.download = download
        self.deployer.update()
        self.assertEqual(self.deployer.state()["deployed_revision"], REVISION)
        self.assert_data_preserved()

    def test_missing_vpn_is_detected_before_running_app_is_stopped(self):
        self.vpn_available = False
        with self.assertRaisesRegex(RuntimeError, "VPN has no valid"):
            self.deployer.deploy(self.bundle, REVISION)
        self.assertFalse(any("stop" in command or "up" in command for command in self.commands))
        self.assertEqual((self.root / "ROOT.war").read_text(), "old-war")
        self.assert_data_preserved()

    def test_changed_vpn_address_updates_bindings_and_input_url_without_a_new_commit(self):
        self.bound_address = "192.168.5.7"
        self.vpn_prefixlen = 32
        self.deployer.save_state({"deployed_revision": REVISION})
        self.deployer.latest = Mock(return_value=REVISION)
        self.deployer.download = Mock()
        self.deployer.update()
        self.assertEqual(self.deployer.environment["FTP_HOST_BIND_ADDRESS"], "192.168.5.2")
        self.assertEqual(self.deployer.environment["FTP_PUBLIC_HOST"], "192.168.5.2")
        self.assertEqual(self.deployer.environment["FORMREADER_INPUT_PUBLIC_URL"], "http://192.168.5.2:8088")
        self.deployer.download.assert_not_called()
        self.assertTrue(any("up" in command for command in self.commands))
        self.assertEqual((self.root / "ROOT.war").read_text(), "old-war")
        self.assert_data_preserved()


if __name__ == "__main__":
    unittest.main()
