#!/usr/bin/env python3
"""Fetch successful main builds and update the existing Docker Compose product."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import urllib.parse


REVISION = re.compile(r"[0-9a-f]{40}\Z")
ARCHIVE_NAME = "docsquare-product.tar.gz"
MAX_PACKAGE_BYTES = 512 * 1024 * 1024


def below(path, root):
    path, root = Path(path).resolve(), Path(root).resolve()
    if path == root or root not in path.parents:
        raise RuntimeError("A deployment path is outside its configured directory")
    return path


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def unpack(archive, destination):
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as package:
        members = package.getmembers()
        if sum(item.size for item in members) > MAX_PACKAGE_BYTES:
            raise RuntimeError("The unpacked package exceeds the size limit")
        for item in members:
            relative = PurePosixPath(item.name)
            if relative.is_absolute() or ".." in relative.parts or not (item.isfile() or item.isdir()):
                raise RuntimeError("The package contains an unsafe archive entry")
            if not relative.parts:
                continue
            target = below(destination.joinpath(*relative.parts), destination)
            if item.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with package.extractfile(item) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)
                target.chmod(0o644)
    # Nginx must be able to read the copied static files.
    for directory, _, _ in os.walk(destination):
        Path(directory).chmod(0o755)


def verify_bundle(bundle, revision):
    bundle = Path(bundle).resolve()
    if not REVISION.fullmatch(revision) or (bundle / "REVISION").read_text().strip() != revision:
        raise RuntimeError("Package revision does not match the requested Git commit")
    expected = set()
    for line in (bundle / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](.+)", line)
        if not match:
            raise RuntimeError("Invalid checksum manifest")
        relative = PurePosixPath(match[2])
        if relative.is_absolute() or ".." in relative.parts:
            raise RuntimeError("Unsafe checksum path")
        target = below(bundle.joinpath(*relative.parts), bundle)
        if target.is_symlink() or not target.is_file() or digest(target) != match[1].lower():
            raise RuntimeError("Package checksum verification failed")
        expected.add(target)
    actual = {item.resolve() for item in bundle.rglob("*") if item.is_file() and item != bundle / "SHA256SUMS"}
    if actual != expected or (bundle / ".env").exists():
        raise RuntimeError("The package contains unlisted files or a runtime .env")
    if not (bundle / "ROOT.war").is_file() or not (bundle / "web/index.html").is_file():
        raise RuntimeError("The Java application or shared web assets are missing")


class Deployer:
    def __init__(self, config):
        self.config = config
        self.root = Path(config["deploy_root"]).resolve()
        self.state_dir = Path(config.get("state_dir", "/var/lib/formreader-cicd"))
        self.cache_dir = Path(config.get("cache_dir", "/var/cache/formreader-cicd"))
        self.state_path = self.state_dir / "state.json"
        self.environment = dict(os.environ)
        self.compose = ["docker", "compose", "--project-name", config["project"],
                        "--project-directory", str(self.root), "--env-file", str(self.root / ".env")]
        for name in ("compose.yaml", "compose.ftp.yaml"):
            self.compose.extend(["-f", str(self.root / name)])

    def run(self, arguments, timeout=180):
        result = subprocess.run(arguments, text=True, capture_output=True, timeout=timeout, env=self.environment)
        if result.returncode:
            # Do not print Docker container environment variables or runtime .env contents.
            raise RuntimeError("Command failed: " + " ".join(arguments[:3]) + "\n" + result.stderr[-3000:])
        return result.stdout.strip()

    def state(self):
        return json.loads(self.state_path.read_text()) if self.state_path.exists() else {}

    def save_state(self, state):
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        temporary.chmod(0o600)
        temporary.replace(self.state_path)

    def latest(self):
        repository = self.config["repository"]
        branch = self.config["branch"]
        output = self.run(["git", "-c", "credential.helper=", "-c", "http.connectTimeout=10",
                           "ls-remote", "https://github.com/" + repository + ".git", "refs/heads/" + branch], timeout=30)
        revision = output.split()[0] if output else ""
        if not REVISION.fullmatch(revision):
            raise RuntimeError("Could not read the configured Git branch")
        return revision

    def container(self, service):
        identity = self.run(self.compose + ["ps", "--all", "-q", service])
        if not identity or "\n" in identity:
            raise RuntimeError("Expected one running " + service + " container")
        return identity

    def mounts(self, identity):
        return json.loads(self.run(["docker", "inspect", "--format", "{{json .Mounts}}", identity]))

    def mount(self, mounts, destination):
        matches = [item for item in mounts if item["Destination"] == destination and item["Type"] == "bind"]
        if len(matches) != 1:
            raise RuntimeError("Expected an existing bind mount for " + destination)
        return below(matches[0]["Source"], self.root)

    def ensure_network(self, repair=False):
        """Use the host VPN address, never a stale .env address or Docker bridge IP."""
        interface = self.config.get("vpn_interface", "formreader-ocr")
        addresses = json.loads(self.run(["ip", "-j", "-4", "address", "show", "dev", interface]))
        candidates = {item["local"]: item["prefixlen"] for device in addresses
                      for item in device.get("addr_info", []) if item.get("scope") == "global"}
        routes = json.loads(self.run(["ip", "-j", "-4", "route", "get", "192.168.0.25"]))
        route = routes[0] if routes else {}
        address = route.get("prefsrc", route.get("src"))
        if route.get("dev") != interface or address not in candidates:
            raise RuntimeError("VPN has no valid route/address for OCR; keeping existing application files and containers")
        network = ipaddress.ip_interface(address + "/" + str(candidates[address])).network
        vpn_pool = ipaddress.ip_network(self.config.get("vpn_network", "192.168.5.0/24"))
        tomcat = self.container("tomcat")
        settings = dict(item.split("=", 1) for item in json.loads(self.run(
            ["docker", "inspect", "--format", "{{json .Config.Env}}", tomcat])) if "=" in item)
        bindings = json.loads(self.run(["docker", "inspect", "--format", "{{json .HostConfig.PortBindings}}", tomcat])) or {}
        ftp_port = settings.get("FTP_PORT", "2121") + "/tcp"
        published = bindings.get(ftp_port) or []
        changed = not published or any(item.get("HostIp") != address for item in published)
        changed = changed or settings.get("FTP_PUBLIC_HOST") != address
        self.environment.update(FTP_HOST_BIND_ADDRESS=address, FTP_PUBLIC_HOST=address)
        input_url = settings.get("FORMREADER_INPUT_PUBLIC_URL", "")
        updated_url = input_url
        if input_url == "auto":
            port = urllib.parse.urlsplit(self.config["health_url"]).port or 80
            updated_url = "http://" + address + ":" + str(port)
        elif input_url:
            parsed = urllib.parse.urlsplit(input_url)
            try:
                old_address = ipaddress.ip_address(parsed.hostname or "")
            except ValueError:
                old_address = None
            if old_address is not None and (old_address in network or old_address in vpn_pool):
                updated_url = urllib.parse.urlunsplit(parsed._replace(netloc=address + (":" + str(parsed.port) if parsed.port else "")))
        if input_url:
            self.environment["FORMREADER_INPUT_PUBLIC_URL"] = updated_url
            changed = changed or updated_url != input_url
        if repair and changed:
            before = self.check()
            print("Refreshing FTP/input endpoints for current VPN address " + address, flush=True)
            self.run(self.compose + ["up", "-d", "--no-deps", "--force-recreate", "tomcat", "nginx"])
            self.wait_ready()
            after = self.check()
            if before["database"] != after["database"] or before["documents"] != after["documents"]:
                raise RuntimeError("Persistent data changed during VPN endpoint refresh")
            print("VPN endpoints refreshed; API and existing database are ready.", flush=True)
        return address

    def check(self):
        for name in ("compose.yaml", "compose.ftp.yaml", ".env"):
            if not (self.root / name).is_file():
                raise RuntimeError("The existing runtime is missing " + name)
        tomcat, nginx = self.container("tomcat"), self.container("nginx")
        mounts = self.mounts(tomcat)
        war = self.mount(mounts, "/usr/local/tomcat/webapps/ROOT.war")
        web = self.mount(self.mounts(nginx), "/opt/formreader/web")
        driver_mounts = [item for item in mounts if item["Destination"].startswith("/usr/local/tomcat/lib/mariadb-java-client-")]
        if len(driver_mounts) != 1:
            raise RuntimeError("Expected one existing MariaDB JDBC driver mount")
        driver = self.mount(mounts, driver_mounts[0]["Destination"])
        if not war.is_file() or not driver.is_file() or not web.is_dir():
            raise RuntimeError("The existing application mounts are not regular files/directories")
        if web in war.parents or web in driver.parents:
            raise RuntimeError("The web mount must not contain the WAR or JDBC driver")
        documents = [item for item in mounts if item["Destination"] == "/var/lib/formreader"]
        if len(documents) != 1 or documents[0]["Type"] != "volume":
            raise RuntimeError("Expected the existing persistent documents volume")
        return {"war": war, "web": web, "driver": driver, "database": self.container("mariadb"),
                "documents": documents[0]["Name"]}

    def wait_ready(self):
        for _ in range(self.config.get("health_attempts", 45)):
            try:
                with urllib.request.urlopen(self.config["health_url"], timeout=3) as response:
                    body = json.load(response)
                if body.get("ok") and body.get("data", {}).get("status") == "UP" and body["data"].get("database") == "MariaDB":
                    return
            except (OSError, ValueError, urllib.error.URLError):
                pass
            time.sleep(self.config.get("health_interval", 2))
        raise RuntimeError("The deployed API did not become ready with its existing MariaDB database")

    def deploy(self, bundle, revision):
        bundle = Path(bundle).resolve()
        verify_bundle(bundle, revision)
        vpn_address = self.ensure_network()
        current = self.check()
        driver = bundle / "lib" / current["driver"].name
        if not driver.is_file():
            raise RuntimeError("Changing the JDBC driver mount/version requires a runtime configuration update")
        backup_base = self.root / ".deploy/backups"
        backup = backup_base / (revision + "-" + str(time.time_ns()))
        backup.mkdir(parents=True, mode=0o700)
        shutil.copy2(current["war"], backup / "ROOT.war")
        shutil.copy2(current["driver"], backup / "driver.jar")
        changed = False
        try:
            changed = True
            self.run(self.compose + ["stop", "nginx", "tomcat"])
            shutil.move(str(current["web"]), str(backup / "web"))
            shutil.copytree(bundle / "web", current["web"])
            shutil.copyfile(bundle / "ROOT.war", current["war"])
            shutil.copyfile(driver, current["driver"])
            current["war"].chmod(0o644)
            current["driver"].chmod(0o644)
            vpn_address = self.ensure_network()
            self.run(self.compose + ["up", "-d", "--no-deps", "--force-recreate", "tomcat", "nginx"])
            self.wait_ready()
            if self.container("mariadb") != current["database"]:
                raise RuntimeError("The database container changed unexpectedly")
            new_documents = [item for item in self.mounts(self.container("tomcat")) if item["Destination"] == "/var/lib/formreader"]
            if len(new_documents) != 1 or new_documents[0].get("Name") != current["documents"]:
                raise RuntimeError("The documents volume changed unexpectedly")
            mounted_war = self.run(["docker", "exec", self.container("tomcat"), "sha256sum", "/usr/local/tomcat/webapps/ROOT.war"])
            if mounted_war.split()[0] != digest(bundle / "ROOT.war"):
                raise RuntimeError("The running Tomcat container did not receive this WAR")
        except BaseException:
            if changed:
                print("Deployment failed; restoring previous application files.", flush=True)
                try:
                    self.run(self.compose + ["stop", "nginx", "tomcat"])
                except Exception as stop_error:
                    print("Could not stop containers during recovery: " + str(stop_error), flush=True)
                if (backup / "web").exists():
                    if current["web"].exists():
                        shutil.rmtree(current["web"])
                    shutil.move(str(backup / "web"), str(current["web"]))
                shutil.copy2(backup / "ROOT.war", current["war"])
                shutil.copy2(backup / "driver.jar", current["driver"])
                self.run(self.compose + ["up", "-d", "--no-deps", "--force-recreate", "tomcat", "nginx"])
                self.wait_ready()
            raise
        state = self.state()
        state.update(deployed_revision=revision, deployed_at=int(time.time()), vpn_address=vpn_address,
                     failed_revision=None, last_error=None)
        self.save_state(state)
        print("Deployed Git commit " + revision + "; API and database readiness verified.", flush=True)
        backups = sorted((item for item in backup_base.iterdir() if item.is_dir() and not item.is_symlink()
                          and re.fullmatch(r"[0-9a-f]{40}-[0-9]+", item.name)), key=lambda item: item.name.rsplit("-", 1)[1], reverse=True)
        for old in backups[5:]:
            shutil.rmtree(below(old, backup_base))

    def download(self, url, destination, maximum=MAX_PACKAGE_BYTES):
        request = urllib.request.Request(url, headers={"User-Agent": "DocSquare-development-deployer"})
        with urllib.request.urlopen(request, timeout=30) as response, Path(destination).open("wb") as output:
            total = 0
            started = time.monotonic()
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                total += len(block)
                if total > maximum or time.monotonic() - started > 300:
                    raise RuntimeError("Package download exceeded its limit")
                output.write(block)

    def update(self, retry=False):
        # Repair a changed VPN endpoint even when this Git revision is already
        # deployed or a previous deployment failed before containers could start.
        self.ensure_network(repair=True)
        revision = self.latest()
        state = self.state()
        if state.get("deployed_revision") == revision:
            print("Already running " + revision)
            return
        if state.get("failed_revision") == revision and not retry:
            print("This revision previously failed; keeping the previous app. Use update --retry after checking logs.")
            return
        self.cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(prefix=revision + "-", dir=self.cache_dir) as temporary:
            temporary = Path(temporary)
            base_url = "https://github.com/" + self.config["repository"] + "/releases/download/dev-" + revision + "/"
            archive = temporary / ARCHIVE_NAME
            checksum = temporary / (ARCHIVE_NAME + ".sha256")
            try:
                self.download(base_url + ARCHIVE_NAME + ".sha256", checksum, maximum=1024)
                self.download(base_url + ARCHIVE_NAME, archive)
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    print("Waiting for a successful CI package for " + revision)
                    return
                raise
            parts = checksum.read_text().split()
            if len(parts) != 2 or parts[1] != ARCHIVE_NAME or not re.fullmatch(r"[0-9a-f]{64}", parts[0]) or digest(archive) != parts[0]:
                raise RuntimeError("Release archive checksum verification failed")
            bundle = temporary / "bundle"
            unpack(archive, bundle)
            verify_bundle(bundle, revision)
            if self.latest() != revision:
                print("A newer main commit arrived; skipping this older package.")
                return
            try:
                self.deploy(bundle, revision)
            except BaseException as error:
                state = self.state()
                state.update(failed_revision=revision, last_error=str(error), failed_at=int(time.time()))
                self.save_state(state)
                raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "update", "status"))
    parser.add_argument("--retry", action="store_true")
    arguments = parser.parse_args()
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        parser.error("Run this command with sudo on the development server")
    config = json.loads(Path("/etc/formreader-cicd/config.json").read_text())
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", config["repository"]) or config["branch"] != "main":
        raise RuntimeError("Only the configured GitHub repository main branch is supported")
    deployer = Deployer(config)
    deployer.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    import fcntl
    with (deployer.state_dir / "update.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Another deployment check is already running.")
            return
        def interrupted(signum, frame):
            raise RuntimeError("Deployment interrupted by signal " + str(signum))
        signal.signal(signal.SIGTERM, interrupted)
        if arguments.command == "check":
            deployer.check()
            deployer.ensure_network()
            print("Existing Compose project, app mounts, database and documents volume: OK")
        elif arguments.command == "status":
            print(json.dumps(deployer.state(), indent=2))
        else:
            deployer.update(retry=arguments.retry)


if __name__ == "__main__":
    main()
