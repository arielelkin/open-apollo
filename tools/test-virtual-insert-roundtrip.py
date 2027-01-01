#!/usr/bin/env python3
"""virtual-insert-roundtrip.py's analysis on a synthetic recording (no hardware, no PipeWire).

Run:  python3 tools/test-virtual-insert-roundtrip.py
"""
import array, importlib.util, math, os, tempfile, wave

spec = importlib.util.spec_from_file_location(
    'roundtrip', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'virtual-insert-roundtrip.py'))
rt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rt)

for names in (('FL', 'FR'), ('FL', 'FR', 'RL', 'RR')):
    ports = ['node:input_' + pos for pos in names]
    assert rt.channel_order(ports[::-1], names) == ports
    try:
        rt.channel_order([ports[0], ports[0]])
    except SystemExit:
        pass
    else:
        raise AssertionError('duplicate left port accepted')

with tempfile.TemporaryDirectory() as tmp:
    rt.write_signal(os.path.join(tmp, 'played.wav'))
    with wave.open(os.path.join(tmp, 'played.wav')) as w:
        played = array.array('h', w.readframes(w.getnframes()))[0::2]
    # What the stream records: the monitor (played, 512 samples of graph delay) on L/R, then
    # Virtual 1 back 131 samples later at half level and Virtual 2 back 100 samples later.
    mon = [v << 16 for v in [0] * 512 + list(played)]
    v1 = [0] * 131 + [v // 2 for v in mon]
    v2 = [0] * 100 + mon
    n = len(mon)
    frames = array.array('i', (s for k in range(n) for s in (mon[k], mon[k], v1[k], v2[k])))
    path = os.path.join(tmp, 'recorded.wav')
    with wave.open(path, 'wb') as w:
        w.setnchannels(4), w.setsampwidth(4), w.setframerate(rt.RATE)
        w.writeframes(frames.tobytes())
    ch = rt.channels(path)
    a, b = rt.analyse(ch[0], ch[2]), rt.analyse(ch[1], ch[3])
    assert a['offset_samples'] == 131 and a['spread'] == 0, a
    assert b['offset_samples'] == 100 and abs(b['tone_change_db']) < 0.05, b
    assert abs(a['tone_change_db'] + 6.02) < 0.05, a
    assert rt.analyse(ch[0], [0] * n) is None                    # silence back: nothing came back

    # pw-record starts first. Its lead is unrelated to the 250 ms click interval.
    # Return clicks at unity but cut only the tone. Including late clicks in the
    # tone window would bias the measured cut.
    def zeros(count):
        return array.array('i', [0]) * count

    for lead in (0, rt.RATE // 2, rt.RATE * 5 // 8, rt.RATE + 273):
        monitor = zeros(lead) + array.array('i', (s << 16 for s in played))
        reply = zeros(131) + monitor
        for k in range(lead + rt.TONE[0] + 131, len(reply)):
            reply[k] //= 2
        result = rt.analyse(monitor, reply)
        assert result and result['offsets'] == [131] * len(rt.CLICKS), (lead, result)
        assert abs(result['tone_change_db'] + 6.02) < 0.01, (lead, result)

    # When the monitor is boosted, the tone can exceed the click detection floor.
    boosted = array.array('i', (s * 3 // 2 for s in monitor))
    result = rt.analyse(boosted, zeros(100) + boosted)
    assert result and result['offsets'] == [100] * len(rt.CLICKS), result

    # Absolute mains hum peaks repeat every 250 ms. Reject those alone, but
    # still measure a real click above the same background.
    for hz in (50, 60):
        period = rt.RATE // hz
        cycle = array.array('i', (round(rt.FULL / 100 * math.sin(2 * math.pi * i / period))
                                  for i in range(period)))
        hum = (cycle * (len(reply) // period + 1))[:len(reply)]
        assert rt.analyse(monitor, hum) is None, hz
        noisy = array.array('i', (s + h for s, h in zip(reply, hum)))
        result = rt.analyse(monitor, noisy)
        assert result and result['offsets'] == [131] * len(rt.CLICKS), result

    # A click missing from the return can alias a delay longer than the 250 ms
    # spacing, giving seven identical, impressively wrong offsets of 320 frames.
    assert rt.analyse(monitor, zeros(rt.RATE // 4 + 320) + monitor) is None
    broken = reply[:]
    broken[lead + rt.CLICKS[3] + 131] = 0
    assert rt.analyse(monitor, broken) is None

    # A missing first click must not shift the reference by one period.
    monitor[lead + rt.CLICKS[0]] = 0
    result = rt.analyse(monitor, reply)
    assert result and result['offsets'] == [131] * (len(rt.CLICKS) - 1), result

    # A missing or truncated tone cannot establish gain.
    end = lead + rt.TONE[0] + rt.RATE
    assert rt.analyse(monitor[:end], reply) is None
    assert rt.analyse(monitor, reply[:end]) is None
    assert rt.analyse(monitor, []) is None
    without_tone = monitor[:lead + rt.TONE[0]] + zeros(rt.RATE * 3)
    assert rt.analyse(without_tone, reply) is None
    assert rt.analyse(monitor, zeros(131) + without_tone) is None
    without_tone[lead + rt.TONE[0]] = rt.FULL // 16
    assert rt.analyse(without_tone, reply) is None
    without_tone[lead + rt.TONE[0] + rt.RATE] = rt.FULL // 4
    assert rt.analyse(monitor, zeros(131) + without_tone) is None
print('ok')
