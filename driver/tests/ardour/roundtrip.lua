-- SPDX-License-Identifier: GPL-2.0-only
-- ardour8-lua prepares and starts the chosen backend itself in both
-- create_session and load_session. Starting it here first forces an
-- extra JACK disconnect and re-registration of the transport ports.
assert(AudioEngine:set_backend("JACK", "Ardour", ""))
local function await(name)
    for i = 1, 50 do
        local f = io.open(arg[1] .. "/" .. name, "r")
        if f then f:close() return end
        sleep(1)
    end
    error("timeout waiting for " .. name)
end
if arg[2] == "replay" then
    local duration = assert(tonumber(arg[3]))
    assert(duration > 0 and duration <= 45)
    assert(load_session(arg[1] .. "/Twin", "Twin"))
    assert(Session:nominal_sample_rate() == 48000)
    assert(Session:sample_rate() == 48000)
    -- An optional replay-only region gain makes low-level LINE takes
    -- measurable without changing the saved samples or session.
    if arg[4] then
        local scale = assert(tonumber(arg[4]))
        assert(scale >= 1 and scale <= 16)
        for t in Session:get_tracks():iter() do
            for r in t:to_track():playlist():region_list():iter() do
                r:to_audioregion():set_scale_amplitude(scale)
            end
        end
    end
    Session:goto_start()
    sleep(1)
    print("TAKE_REOPENED")
    await("play")
    Session:request_roll(ARDOUR.TransportRequestSource.TRS_UI)
    sleep(duration)
    Session:request_stop(false, false, ARDOUR.TransportRequestSource.TRS_UI)
    sleep(1)
    print("REPLAY_STOPPED")
    await("disconnected")
    close_session()
    print("REPLAY_COMPLETE")
    return
end
assert(arg[2] == "record")
assert(create_session(arg[1] .. "/Twin", "Twin", 48000))
assert(Session:nominal_sample_rate() == 48000)
assert(Session:sample_rate() == 48000)
local track = Session:new_audio_track(2, 2, nil, 1, "Twin test", -1,
                                      ARDOUR.TrackMode.Normal, true):front()
local function arm(value)
    track:rec_enable_control():set_value(value, PBD.GroupControlDisposition.UseGroup)
    sleep(1)
    assert(track:rec_enable_control():get_value() == value)
end
arm(1)
print("TRACK_READY")
await("start")
Session:maybe_enable_record()
Session:request_roll(ARDOUR.TransportRequestSource.TRS_UI)
sleep(1)
assert(Session:actively_recording())
print("TAKE_ACTIVE")
await("stop")
Session:request_stop(false, false, ARDOUR.TransportRequestSource.TRS_UI)
sleep(1)
arm(0)
Session:disable_record(false, true)
assert(Session:save_state("") == 0)
if arg[3] == "disconnect" then
    print("SAVED_ON_DISK")
    await("unplugged")
end
close_session()
print("TAKE_SAVED")
