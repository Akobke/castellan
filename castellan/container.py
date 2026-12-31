"""What is different when Castellan runs from its container image. The image's start script sets the variables; docs/DOCKER.md explains the rest."""
from __future__ import annotations

import os

UPDATE = ("Castellan runs in a container, so its program cannot be changed from inside. To update it, pull a new image on the host: "
          "docker compose pull && docker compose up -d")


def inside() -> bool:
    return os.environ.get("CASTELLAN_CONTAINER") == "1"


def commit() -> str:
    """The commit the image was built from; the image contains no Git history."""
    return os.environ.get("CASTELLAN_COMMIT", "")


def dashboard_address(cfg) -> tuple[str, int]:
    """Where the dashboard listens. In a container the image decides, because Docker publishes one fixed port there. This is not written to
    the configuration, so a configuration moved to a normal installation does not open its dashboard to the network."""
    if inside():
        return "0.0.0.0", 8787
    return cfg.get("dashboard.host"), int(cfg.get("dashboard.port"))
