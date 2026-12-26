-- SPDX-License-Identifier: GPL-2.0-only
ardour {
    ["type"] = "SessionInit",
    name = "Open Apollo stereo",
    description = [[Route a new 48 kHz JACK session from LINE 1/2 through a stereo track to the master and MON L/R. Works with the desktop or private stereo devices.]]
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

    if engine:current_backend_name() ~= "JACK" or Session:sample_rate() ~= 48000
        or Session:nominal_sample_rate() ~= 48000
        or not available(source, ARDOUR.PortFlags.IsOutput)
        or not available(sink, ARDOUR.PortFlags.IsInput) then
        error ("Start the Apollo desktop or private stereo session, then use JACK at 48 kHz")
    end
    assert (Session:monitor_out():isnil(), "This template requires a stereo master without a monitor section")
    assert (Session:get_tracks():size() == 0 and not master:isnil()
        and master:input():n_ports():n_audio() == 2 and master:output():n_ports():n_audio() == 2,
        "Expected an empty session with a stereo master")

    local track = Session:new_audio_track (2, 2, nil, 1, "LINE 1-2",
        ARDOUR.PresentationInfo.max_order, ARDOUR.TrackMode.Normal, false):front()
    -- The hardware may already be monitoring LINE. Do not mix in a delayed copy.
    local monitor = track:monitoring_control()
    local disk = ARDOUR.MonitorChoice.MonitorDisk
    monitor:set_value (disk, PBD.GroupControlDisposition.NoGroup)
    -- Ardour applies the change in its process thread. Saving immediately
    -- can persist the previous setting even when the next block succeeds.
    for i = 1, 100 do
        if monitor:get_value() == disk then break end
        ARDOUR.LuaAPI.usleep (10000)
    end
    assert (monitor:get_value() == disk, "Could not select disk monitoring")

    local function patch (port, target)
        -- New sessions may already have hardware auto-connections to
        -- another device. Do not retain those beside the Apollo route.
        if port:connected() then port:disconnect_all() end
        assert (not port:connected(), "Could not clear auto-connections for " .. port:name())
        port:connect(target)
        assert (port:connected_to(target), "Check routing for " .. port:name())
    end
    for i, side in ipairs(sides) do
        patch (track:input():nth(i-1), source .. side)
        patch (track:output():nth(i-1), master:input():nth(i-1):name())
        patch (master:output():nth(i-1), sink .. side)
    end
    assert (Session:save_state("") == 0, "Could not save stereo routing")
end end
