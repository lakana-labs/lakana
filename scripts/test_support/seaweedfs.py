"""One SeaweedFS server per test process, emptied for each use.

Starting SeaweedFS costs a few seconds; emptying its buckets costs a few milliseconds. Every
integration module that needs object storage asks `shared_seaweedfs` instead of starting a
container of its own: the first ask in a process (the whole run, or one `pytest -n` worker)
starts the server, every ask deletes all buckets first (so the module finds the same empty
store a fresh container would give it and creates its own `lakana` bucket), and
`pytest_unconfigure` stops it. A process runs one module's fixture at a time, so two uses never
overlap. A test that needs identity keys other than the default ones starts its own
`SeaweedFsContainer`.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Generator
from contextlib import contextmanager

from minio import Minio
from minio.deleteobjects import DeleteObject
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

_LOCK = threading.Lock()
_SERVER: list[SeaweedFsContainer] = []


class SeaweedFsContainer(DockerContainer):
    """A SeaweedFS container exposing an S3-compatible gateway.

    Mirrors the interface of testcontainers' S3 container class (`get_client`, `get_config`,
    `.access_key`/`.secret_key`). SeaweedFS's S3 gateway refuses anonymous requests once an
    identity config is supplied, so a single-identity config is generated per instance and
    copied into the container through the Docker API (no host bind mount, which sandboxed or
    remote-daemon Docker setups cannot always translate).

    Parameters
    ----------
    image
        Docker image to use.
    port
        Port the S3 gateway listens on inside the container.
    access_key
        Access key for the one identity this container is configured with.
    secret_key
        Secret key for that identity.
    """

    def __init__(
        self,
        image: str = "chrislusf/seaweedfs:4.47",
        port: int = 8333,
        access_key: str = "lakanatest",
        secret_key: str = "lakanatestsecret12345",
    ) -> None:
        super().__init__(image, _wait_strategy=LogMessageWaitStrategy("Starting S3 API Server"))
        self.port = port
        self.access_key = access_key
        self.secret_key = secret_key

        identity_config = json.dumps(
            {
                "identities": [
                    {
                        "name": "lakanatest",
                        "credentials": [{"accessKey": access_key, "secretKey": secret_key}],
                        "actions": ["Admin", "Read", "Write"],
                    }
                ]
            }
        )
        self.with_exposed_ports(self.port)
        self.with_copy_into_container(identity_config.encode(), "/etc/seaweedfs/s3.json")
        # Without a limit of its own the server takes the free disk space, about one volume per
        # free gigabyte. A bucket asks for seven and the server's own log for as many, so on a
        # nearly full disk every upload answers 500. Volumes are not allocated ahead.
        self.with_command(
            f"server -s3 -s3.port={self.port} -s3.config=/etc/seaweedfs/s3.json "
            "-volume.max=200 "
            "-dir=/data -ip.bind=0.0.0.0"
        )

    def get_client(self) -> Minio:
        """Return a `minio`-SDK client for the running container.

        Returns
        -------
        Minio
            A client for this container's one configured identity.
        """
        config = self.get_config()
        return Minio(
            endpoint=config["endpoint"],
            access_key=config["access_key"],
            secret_key=config["secret_key"],
            secure=False,
        )

    def get_config(self) -> dict[str, str]:
        """Return this container's endpoint and credentials.

        Returns
        -------
        dict[str, str]
            `endpoint`, `access_key`, `secret_key`.
        """
        host_ip = self.get_container_host_ip()
        exposed_port = self.get_exposed_port(self.port)
        return {
            "endpoint": f"{host_ip}:{exposed_port}",
            "access_key": self.access_key,
            "secret_key": self.secret_key,
        }


def _empty(server: SeaweedFsContainer) -> None:
    """Delete every object and bucket on the server.

    Parameters
    ----------
    server
        The running server.

    Raises
    ------
    RuntimeError
        If an object cannot be deleted.
    """
    client = server.get_client()
    for bucket in client.list_buckets():
        names = [
            DeleteObject(item.object_name)
            for item in client.list_objects(bucket.name, recursive=True)
            if item.object_name
        ]
        for error in client.remove_objects(bucket.name, names):
            raise RuntimeError(f"could not empty {bucket.name}: {error}")
        client.remove_bucket(bucket.name)


@contextmanager
def shared_seaweedfs() -> Generator[SeaweedFsContainer]:
    """Give the process's one SeaweedFS server, with no bucket on it.

    Yields
    ------
    SeaweedFsContainer
        The running server, empty.
    """
    with _LOCK:
        if not _SERVER:
            server = SeaweedFsContainer()
            server.start()
            _SERVER.append(server)
        server = _SERVER[0]
    _empty(server)
    yield server


def stop_shared_seaweedfs() -> None:
    """Stop the process's server, if one was started."""
    with _LOCK:
        while _SERVER:
            _SERVER.pop().stop()
