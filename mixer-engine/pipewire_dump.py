# SPDX-License-Identifier: GPL-2.0-only
"""Decode one-shot PipeWire graphs and label verified stereo endpoints."""

import json
import subprocess
import time


def graph_objects(data):
    """Read one pw-dump snapshot, including on PipeWire 1.0.x."""
    # Until PipeWire c36c028dd, a one-shot dump could also emit monitor
    # removal notices on either side of the graph. Those events are not
    # part of the snapshot. An ID may already have been reused in it.
    if isinstance(data, bytes):
        data = data.decode("utf-8")
    decoder = json.JSONDecoder()
    graph = None
    pos = 0
    while pos < len(data):
        if data[pos].isspace():
            pos += 1
            continue
        items, pos = decoder.raw_decode(data, pos)
        if isinstance(items, list) and len(items) == 1 and isinstance(items[0], dict):
            item = items[0]
            key = item.get("id")
            if type(key) is int and key >= 0 and item in (
                    {"id": key}, {"id": key, "info": None}, {"id": key, "props": None}):
                continue
        if (graph is not None or not isinstance(items, list) or not items
                or not all(isinstance(o, dict) and isinstance(o.get("type"), str) for o in items)):
            raise ValueError("unexpected PipeWire graph data")
        graph = items
    if graph is None:
        raise ValueError("missing PipeWire graph")
    return graph


PRETTY_NAME = "http://jackaudio.org/metadata/pretty-name"


def _unnamed_port(graph, name, port, channel, direction, serial, bridge_pid):
    """Match the published desktop device or the private bridge process."""
    def props(obj):
        return (obj.get("info") or {}).get("props") or {}

    metadata, = [o["metadata"] for o in graph if o["type"].endswith(":Metadata")
                 and o["props"].get("metadata.name") == "default"]
    node, = [o for o in graph if o["type"].endswith(":Node")
             and props(o).get("node.name") == name]
    if bridge_pid is not None:
        client, = [o for o in graph if o["type"].endswith(":Client")
                   and o["id"] == props(node)["client.id"]]
        if props(client)["pipewire.sec.pid"] != bridge_pid:
            return None
    elif serial is None or str(props(node)["object.serial"]) != str(serial):
        return None
    subject, = [o["id"] for o in graph if o["type"].endswith(":Port")
                and props(o).get("node.id") == node["id"]
                and props(o).get("port.name") == port
                and props(o).get("port.direction") == direction
                and props(o).get("audio.channel") == channel]
    if type(subject) is int and 0 < subject < 2**31 and not any(
            m["subject"] == subject and m["key"] == PRETTY_NAME for m in metadata):
        return subject
    return None


def label_stereo_ports(env, names, *, published=None, bridge_pid=None):
    """Set optional JACK display names once, without renaming routable ports."""
    # Stay well inside the private bridge heartbeat even when a tool hangs.
    deadline = time.monotonic() + .2

    def run(*argv):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return subprocess.check_output(argv, env=env, timeout=remaining, start_new_session=True,
                                       stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    try:
        for kind, prefix, direction, labels in (
                ("source", "capture", "out", ("Apollo Input 1", "Apollo Input 2")),
                ("sink", "playback", "in", ("Apollo MON L", "Apollo MON R"))):
            serial = published[kind][1] if published is not None else None
            for channel, label in zip(("FL", "FR"), labels):
                # pw-metadata takes a reusable global ID. Resolve it immediately
                # before each write. PipeWire drops the property on port removal.
                graph = graph_objects(run("pw-dump"))
                subject = _unnamed_port(graph, names[kind], f"{prefix}_{channel}", channel,
                                        direction, serial, bridge_pid)
                if subject is not None:
                    run("pw-metadata", "-n", "default", str(subject), PRETTY_NAME, label, "text/plain")
    except (OSError, subprocess.SubprocessError, AttributeError, LookupError, TypeError, ValueError):
        # A missing tool, metadata store or port must never prevent audio.
        return
