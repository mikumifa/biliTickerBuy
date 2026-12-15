"""Remote ticket-grabbing support (client, server and CDN fan-out).

The package is intentionally split into small pieces:

* :mod:`remote.protocol` - wire format, validation and request signing.
* :mod:`remote.client` - HTTP client for one remote cluster.
* :mod:`remote.clusters` - cluster endpoints, manifests and target parsing.
* :mod:`remote.fanout` - fan one logical job out to several CDN clusters.
* :mod:`remote.server` - headless HTTP API that runs the real buy task.
* :mod:`remote.runner` - local process that drives remote jobs and writes logs.
"""

from __future__ import annotations

from .protocol import (
    PROTOCOL_VERSION,
    SERVICE_NAME,
    RemoteJobSpec,
    RemoteProtocolError,
)

__all__ = [
    "PROTOCOL_VERSION",
    "SERVICE_NAME",
    "RemoteJobSpec",
    "RemoteProtocolError",
]
