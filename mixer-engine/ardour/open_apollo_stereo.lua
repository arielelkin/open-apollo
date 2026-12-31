-- SPDX-License-Identifier: GPL-2.0-only
ardour {
    ["type"] = "SessionInit",
    name = "Open Apollo stereo",
    description = [[Route a new 48 kHz JACK session from LINE 1/2 through a stereo track to the master and MON L/R. Check Ardour's separate metronome and audition outputs before use.]]
}

function factory () return function ()
    local engine = Session:engine()
    local master = Session:master_out()
    local source = "Apollo Twin MkII LINE 1/2:capture_"
    local sink = "Apollo Twin MkII MON L/R:playback_"
    local sides = {"FL", "FR"}

    local function available (name, flags)
        local _, args = engine:get_backend_ports ("", ARDOUR.DataType("audio"), flags, C.StringVector())
        local found = {}
        for port in args[4]:iter() do found[port] = true end
        return found[name .. "FL"] and found[name .. "FR"]
    end

    if engine:current_backend_name() ~= "JACK/Pipewire" or Session:sample_rate() ~= 48000
        or Session:nominal_sample_rate() ~= 48000
        or not available(source, ARDOUR.PortFlags.IsOutput)
        or not available(sink, ARDOUR.PortFlags.IsInput) then
        error ("Start the Apollo desktop or private stereo session, then use JACK at 48 kHz")
    end
    assert (Session:monitor_out():isnil(), "This template requires a stereo master without a monitor section")
    assert (Session:get_tracks():size() == 0 and not master:isnil()
        and master:input():n_ports():n_audio() == 2 and master:output():n_ports():n_audio() == 2,
        "Expected an empty session with a stereo master")

    local track = Session:new_audio_track (2, 2, ARDOUR.RouteGroup(), 1, "LINE 1-2",
        ARDOUR.PresentationInfo.max_order, ARDOUR.TrackMode.Normal, false, false):front()
    -- With external monitoring, Auto silences the track during capture
    -- and replays the take from disk. Forcing Disk during capture can
    -- expose part of the new take during the transport stop fade.
    -- Keep software input monitoring off in other profiles too.
    local monitor = track:monitoring_control()
    local choice = ARDOUR.MonitorChoice.MonitorDisk
    if ARDOUR.config():get_monitoring_model() == ARDOUR.MonitorModel.ExternalMonitoring
        and Session:cfg():get_session_monitoring() == ARDOUR.MonitorChoice.MonitorAuto
        and Session:cfg():get_record_mode() ~= ARDOUR.RecordMode.RecSoundOnSound then
        choice = ARDOUR.MonitorChoice.MonitorAuto
    end
    monitor:set_value (choice, PBD.GroupControlDisposition.NoGroup)
    -- Ardour applies the change in its process thread. Saving immediately
    -- can persist the previous setting even when the next block succeeds.
    for i = 1, 100 do
        if monitor:get_value() == choice then break end
        ARDOUR.LuaAPI.usleep (10000)
    end
    assert (monitor:get_value() == choice, "Could not set track monitoring")

    local function patch (port, target)
        -- Ardour can connect a new track to Master on its auto-connect
        -- thread. Keep that link. An empty port is not a required step.
        if not port:connected_to(target) then
            if port:connected() then port:disconnect_all() end
            port:connect(target)
        end
        -- PipeWire can report the old physical link briefly after a change.
        -- Wait for the exclusive route without issuing the edit a second time.
        for i = 1, 100 do
            local _, ports = engine:get_backend_ports ("", ARDOUR.DataType("audio"), 0, C.StringVector())
            local count = 0
            for peer in ports[4]:iter() do
                if port:connected_to(peer) then count = count + 1 end
            end
            if count == 1 and port:connected_to(target) then return end
            ARDOUR.LuaAPI.usleep (10000)
        end
        error ("Check routing for " .. port:name())
    end
    for i, side in ipairs(sides) do
        patch (track:input():nth(i-1), source .. side)
        patch (track:output():nth(i-1), master:input():nth(i-1):name())
        patch (master:output():nth(i-1), sink .. side)
    end
    assert (Session:save_state("") == 0, "Could not save stereo routing")
end end
