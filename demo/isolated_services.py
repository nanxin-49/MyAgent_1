"""Owned, disposable loopback Redis/Chroma. Never uses Compose or shared volumes."""
import json
import subprocess
import time
import uuid

import httpx
import redis


class IsolatedServices:
    def __init__(self, run_id=None):
        self.run_id = run_id or uuid.uuid4().hex
        if len(self.run_id) != 32 or any(c not in "0123456789abcdef" for c in self.run_id):
            raise ValueError("run_id must be a UUID hex string")
        self.network = "cartcare-ui-" + self.run_id
        self.names = [self.network + "-redis", self.network + "-chroma"]
        self._network_created = False

    @staticmethod
    def _docker(*args, check=True):
        proc = subprocess.run(["docker", *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)
        if check and proc.returncode:
            # Do not echo arbitrary CLI output into the UI or leak inherited settings.
            raise RuntimeError("Docker operation failed: " + args[0] + "; check Docker Desktop and image connectivity")
        return proc

    def _port(self, name, port):
        value = self._docker("port", name, str(port) + "/tcp").stdout.strip()
        return int(value.splitlines()[0].rsplit(":", 1)[1])

    def __enter__(self):
        try:
            self._docker("network", "create", "--label", "com.cartcare.demo.run=" + self.run_id, self.network)
            self._network_created = True
            for name, image, port, options, command in (
                (self.names[0], "redis:7-alpine", 6379, [], ["redis-server", "--save", "", "--appendonly", "no"]),
                (self.names[1], "chromadb/chroma:0.5.23", 8000,
                 ["-e", "ANONYMIZED_TELEMETRY=FALSE", "-e", "IS_PERSISTENT=FALSE"], []),
            ):
                self._docker("run", "-d", "--name", name, "--network", self.network,
                             "--label", "com.cartcare.demo.run=" + self.run_id,
                             "-p", f"127.0.0.1::{port}", *options, image, *command)
            self.redis_url = f"redis://127.0.0.1:{self._port(self.names[0], 6379)}/0"
            self.chroma_port = self._port(self.names[1], 8000)
            client = redis.Redis.from_url(self.redis_url, socket_connect_timeout=1, socket_timeout=1)
            try:
                deadline = time.monotonic() + 60
                with httpx.Client(trust_env=False, timeout=2) as http:
                    while True:
                        try:
                            if client.ping():
                                response = http.get(f"http://127.0.0.1:{self.chroma_port}/api/v1/heartbeat")
                                response.raise_for_status()
                                break
                        except (redis.RedisError, httpx.HTTPError):
                            if time.monotonic() >= deadline:
                                raise RuntimeError("Isolated Redis/Chroma did not become ready") from None
                            time.sleep(.5)
            finally:
                client.close()
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        # Match both exact name and ownership label before removing anything.
        for name in reversed(self.names):
            result = self._docker("inspect", "--format", '{{json .Config.Labels}}', name, check=False)
            if result.returncode:
                continue
            labels = json.loads(result.stdout) or {}
            if labels.get("com.cartcare.demo.run") != self.run_id:
                raise RuntimeError("Refusing to remove a container not owned by this demo")
            self._docker("rm", "--force", name)
        if self._network_created:
            result = self._docker("network", "inspect", "--format", '{{json .Labels}}', self.network)
            if (json.loads(result.stdout) or {}).get("com.cartcare.demo.run") != self.run_id:
                raise RuntimeError("Refusing to remove a network not owned by this demo")
            self._docker("network", "rm", self.network)
            self._network_created = False

    def __exit__(self, *_args):
        self.close()
