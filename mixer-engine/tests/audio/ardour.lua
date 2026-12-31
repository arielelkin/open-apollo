-- SPDX-License-Identifier: GPL-2.0-only
-- Run the same setup hook as Ardour's New Session dialog, then check
-- that the saved routing also works in a different Ardour process.
local dir, action, template = arg[1], arg[2], arg[3]
assert (AudioEngine:set_backend("JACK/Pipewire", "Ardour", ""))
local software = action == "software"
if action == "record" or software then
    local name = software and "Other" or "Twin"
    assert (create_session(dir .. "/" .. name, name, 48000))
    -- Keep the fixture on the float WAVE format checked by mono_data.
    Session:cfg():set_native_file_header_format(ARDOUR.HeaderFormat.WAVE)
    Session:cfg():set_native_file_data_format(ARDOUR.SampleFormat.Float)
    if arg[4] == "physical" then
        -- Reproduce Ardour's initial Master route to another audio device.
        local outputs = Session:master_out():output()
        assert (outputs:nth(0):connected_to("qa_sink:L") and outputs:nth(1):connected_to("qa_sink:R"))
    end
    function ardour(meta) assert (meta.type == "SessionInit") end
    dofile (template)
    factory()()
    assert (not pcall(factory()), "template accepted a populated session")
else
    assert (action == "replay")
    assert (load_session(dir .. "/Twin", "Twin"))
end

assert (Session:sample_rate() == 48000 and Session:get_tracks():size() == 1)
local track
for t in Session:get_tracks():iter() do track = t end
local arm = track:rec_enable_control()
sleep(1)
assert (arm:get_value() == 0)
assert (Session:cfg():get_use_transport_fades())
assert (ARDOUR.RecordMode.RecSoundOnSound ~= nil)
if software then
    assert (ARDOUR.config():get_monitoring_model() == ARDOUR.MonitorModel.SoftwareMonitoring)
    assert (track:monitoring_control():get_value() == ARDOUR.MonitorChoice.MonitorDisk)
    assert (track:monitoring_state() == ARDOUR.MonitorState.MonitoringDisk)
else
    assert (ARDOUR.config():get_monitoring_model() == ARDOUR.MonitorModel.ExternalMonitoring)
    assert (track:monitoring_control():get_value() == ARDOUR.MonitorChoice.MonitorAuto)
end
-- Check the live graph after auto-connect settles, including on reopen.
-- An extra output can leave the audio at MON unchanged.
local function exclusive (port, target)
    local _, links = Session:engine():get_connections ("Ardour:" .. port:name(), C.StringVector())
    assert (links[2]:size() == 1 and port:connected_to(target), "Unexpected routing for " .. port:name())
end
local function check_routes ()
    local master = Session:master_out()
    for i, side in ipairs({"FL", "FR"}) do
        exclusive (track:input():nth(i-1), "Apollo Twin MkII LINE 1/2:capture_" .. side)
        exclusive (track:output():nth(i-1), master:input():nth(i-1):name())
        exclusive (master:output():nth(i-1), "Apollo Twin MkII MON L/R:playback_" .. side)
    end
end
-- Unlink live ports before the command-line host unregisters them.
-- Leave the saved connections intact for the next process.
local function finish ()
    for i = 0, 1 do
        track:input():nth(i):disconnect_all()
        track:output():nth(i):disconnect_all()
        Session:master_out():output():nth(i):disconnect_all()
    end
    sleep(1)
    close_session()
    print ("DONE " .. action)
end
check_routes()
if software then
    finish()
    return
end
if action == "replay" then
    -- Prove that the saved routing respects the master mute. Any output
    -- during this pass fails the sample comparison outside the real take.
    local mute = Session:master_out():mute_control()
    assert (mute:get_value() == 0)
    mute:set_value(1, PBD.GroupControlDisposition.NoGroup)
    sleep(1)
    assert (mute:get_value() == 1)
    Session:goto_start()
    Session:request_roll(ARDOUR.TransportRequestSource.TRS_UI)
    sleep(2)
    assert (Session:transport_sample() > 48000)
    Session:request_stop(false, true, ARDOUR.TransportRequestSource.TRS_UI)
    sleep(1)
    mute:set_value(0, PBD.GroupControlDisposition.NoGroup)
    sleep(1)
    assert (mute:get_value() == 0)
end
Session:goto_start()
if action == "record" then
    arm:set_value(1, PBD.GroupControlDisposition.NoGroup)
    sleep(1)
    assert (arm:get_value() == 1)
    Session:maybe_enable_record()
end
Session:request_roll(ARDOUR.TransportRequestSource.TRS_UI)
sleep(1)
check_routes()
if action == "record" then
    assert (Session:actively_recording())
    assert (track:monitoring_state() == ARDOUR.MonitorState.MonitoringSilence)
    print ("RECORDING")
    sleep(4)
else
    assert (track:monitoring_state() == ARDOUR.MonitorState.MonitoringDisk)
    print ("PLAYING")
    sleep(6)
end
Session:request_stop(false, true, ARDOUR.TransportRequestSource.TRS_UI)
sleep(1)
check_routes()
if action == "record" then
    arm:set_value(0, PBD.GroupControlDisposition.NoGroup)
    sleep(1)
    Session:disable_record(false, true)
    assert (Session:save_state("") == 0)
end
finish()
