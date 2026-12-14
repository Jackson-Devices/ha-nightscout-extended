"""Docker stand-in for the parity isolation test.

It stores containers and networks for one process tree. It is not a daemon and
it never talks to a real Docker socket.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys


def _state_path() -> Path:
    raw = os.environ.get("PARITY_FAKE_DOCKER")
    if not raw:
        print("PARITY_FAKE_DOCKER is not set", file=sys.stderr)
        raise SystemExit(2)
    return Path(raw)


def _load() -> dict:
    path = _state_path()
    if not path.exists():
        return {"containers": {}, "networks": {}}
    return json.loads(path.read_text())


def _save(state: dict) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2) + "\n")


def _labels(argv: list[str]) -> dict[str, str]:
    labels: dict[str, str] = {}
    index = 0
    while index < len(argv):
        if argv[index] == "--label" and index + 1 < len(argv):
            key, value = argv[index + 1].split("=", 1)
            labels[key] = value
            index += 2
            continue
        index += 1
    return labels


def _host_port(publish: str | None) -> str | None:
    """Return the host port from ``127.0.0.1:32944:1337``. None when the container is unpublished."""
    if not publish:
        return None
    host, separator, _container = publish.rpartition(":")
    if not separator:
        return None
    return host.rsplit(":", 1)[-1]


def _flag(argv: list[str], name: str) -> str | None:
    if name not in argv:
        return None
    return argv[argv.index(name) + 1]


def _format_label(template: str, labels: dict[str, str]) -> str:
    if 'index .Config.Labels "' in template or 'index .Labels "' in template:
        key = template.split('"', 2)[1]
        return labels.get(key, "")
    if ".Config.Image" in template and "disposable" in template:
        image = labels.get("__image__", "")
        disposable = labels.get("org.nightscout.parity.disposable", "")
        return f"{image} {disposable}"
    if ".Name" in template and ".State.Status" in template:
        return "synthetic running"
    return template


def main(argv: list[str]) -> int:
    state = _load()
    if not argv:
        return 2
    if argv[0] == "container" and argv[1:] and argv[1] == "inspect":
        name = argv[-1]
        if name not in state["containers"]:
            print(f"no such container: {name}", file=sys.stderr)
            return 1
        return 0
    if argv[0] == "inspect":
        template = ""
        if "--format" in argv:
            template = argv[argv.index("--format") + 1]
        name = argv[-1]
        kind = "containers" if argv[1:3] == ["--type", "container"] or name in state["containers"] else "networks"
        if name not in state[kind]:
            print(f"no such object: {name}", file=sys.stderr)
            return 1
        if template:
            print(_format_label(template, state[kind][name]["labels"]))
        return 0
    if argv[0] == "rm":
        names = [item for item in argv[1:] if not item.startswith("-")]
        for name in names:
            if name not in state["containers"]:
                print(f"no such container: {name}", file=sys.stderr)
                return 1
            del state["containers"][name]
        _save(state)
        return 0
    if argv[0] == "network" and argv[1] == "inspect":
        template = ""
        if "--format" in argv:
            template = argv[argv.index("--format") + 1]
        name = argv[-1]
        if name not in state["networks"]:
            print(f"no such network: {name}", file=sys.stderr)
            return 1
        if template:
            print(_format_label(template, state["networks"][name]["labels"]))
        return 0
    if argv[0] == "network" and argv[1] == "rm":
        name = argv[-1]
        if name not in state["networks"]:
            print(f"no such network: {name}", file=sys.stderr)
            return 1
        del state["networks"][name]
        _save(state)
        return 0
    if argv[0] == "network" and argv[1] == "create":
        name = argv[-1]
        if name in state["networks"]:
            print(f"network exists: {name}", file=sys.stderr)
            return 1
        state["networks"][name] = {"labels": _labels(argv)}
        _save(state)
        print(name)
        return 0
    if argv[0] == "run":
        name = _flag(argv, "--name")
        if not name:
            print("docker run requires --name", file=sys.stderr)
            return 1
        if name in state["containers"]:
            print(f"container exists: {name}", file=sys.stderr)
            return 1
        labels = _labels(argv)
        labels["__image__"] = argv[-1]
        publish = _flag(argv, "-p")
        host_port = _host_port(publish)
        if host_port is not None:
            for other, info in state["containers"].items():
                if _host_port(info.get("publish")) == host_port:
                    print(f"port {host_port} already published by {other}", file=sys.stderr)
                    return 1
        state["containers"][name] = {
            "labels": labels,
            "network": _flag(argv, "--network"),
            "publish": publish,
        }
        _save(state)
        print(name)
        return 0
    print(f"unsupported docker command: {' '.join(argv)}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
