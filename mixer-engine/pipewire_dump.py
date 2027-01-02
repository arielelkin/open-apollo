# SPDX-License-Identifier: GPL-2.0-only
"""Read PipeWire snapshots and identify native Apollo PCM nodes."""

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
    for obj in graph:
        if obj["type"] not in ("PipeWire:Interface:Node", "PipeWire:Interface:Device"):
            continue
        info = obj.get("info")
        if (type(obj.get("id")) is not int or obj["id"] < 0
                or (info is not None and not isinstance(info, dict))
                or (info and info.get("props") is not None and not isinstance(info["props"], dict))):
            raise ValueError("invalid PipeWire node or device")
    return graph


def alsa_cards(props):
    return {str(props[k]) for k in ("alsa.card", "api.alsa.card", "api.alsa.pcm.card")
            if k in props}


def apollo_pcm_cards(pcm, devices, kind):
    """Card IDs reported for an Apollo PCM, empty if unknown, None for other PCMs."""
    direction = "playback" if kind == "Sink" else "capture"
    if (pcm.get("alsa.driver_name") != "ua_apollo"
            or pcm.get("media.class") != "Audio/" + kind
            or pcm.get("api.alsa.pcm.stream", direction) != direction
            or str(pcm.get("api.alsa.pcm.device", 0)) != "0"):
        return None
    device = devices.get(str(pcm.get("device.id")), {})
    if device.get("alsa.driver_name", "ua_apollo") != "ua_apollo":
        return None
    return alsa_cards(pcm) | alsa_cards(device)
