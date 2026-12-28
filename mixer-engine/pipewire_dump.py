# SPDX-License-Identifier: GPL-2.0-only
"""Decode one-shot pw-dump output from text or UTF-8 bytes."""

import json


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
