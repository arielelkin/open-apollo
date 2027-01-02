//! One explicit local panel operation at a time. Never use the engine SET
//! path. Neither an acknowledgement nor an offer is a new knob reading.
use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::time::{Duration, Instant};

use rack::{Action, Control, ControlId};

use crate::{EngineMixer, PanelControl};

mod twin_mkii;
use twin_mkii::parse;

const OFFER: &str = "/devices/0/PanelMonitorOffer";
const LIMIT: Duration = Duration::from_secs(13);
const PHANTOM_OFF_DECLINED: &str = "48V off declined. Check the Apollo front panel.";
const PREVIEW_WINDOW: Duration = Duration::from_millis(500);

#[derive(Debug)]
struct Offer {
    message: String,
    id: ControlId,
    target: (u8, bool),
    label: &'static str,
    input: Option<usize>,
    runtime: Option<(PanelControl, u8)>,
    // Stop painting the preview if the hardware moves to a third value.
    preview_from: Option<u8>,
    desktop3: bool,
    outputs: Option<twin_mkii::OutputRequest>,
    // The guarded PAD, like MIC/LINE, requires an exact target readback.
    parked_pad: bool,
    phantom_peer: Option<u8>,
}

impl Offer {
    fn physical_control(&self) -> bool {
        use PanelControl::*;
        self.desktop3 && !self.parked_pad && matches!(self.runtime,
            Some((Level | Mute | Headphones(_) | Dim | Mono | Gain(_) | LowCut(_) | Phase(_) | MicPad(_), _)))
    }
}

// Only the optional Linux transport constructs successful wire receipts.
#[cfg_attr(not(all(feature = "panel-compat", target_os = "linux")), allow(dead_code))]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Receipt {
    Confirmed,
    // The output owner names the only grant that can continue this gesture.
    Applied([u8; 32]),
    // The local worker stopped before sending any bytes. The grant is unused.
    NotSent,
    // The owner explicitly reports no dispatch for the submitted line.
    Declined,
    // The target was observed, then the panel moved again.
    Changed,
    Unknown,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Protocol {
    Supervised,
    Runtime,
    Outputs(i64),
}

#[cfg(all(feature = "panel-compat", target_os = "linux"))]
fn connect_local(path: &Path, protocol: Protocol) -> std::io::Result<std::os::unix::net::UnixStream> {
    use rustix::net::{self, AddressFamily, SocketAddrUnix, SocketFlags, SocketType};

    let fd = net::socket_with(AddressFamily::UNIX, SocketType::STREAM,
                              SocketFlags::CLOEXEC | SocketFlags::NONBLOCK, None)?;
    net::connect(&fd, &SocketAddrUnix::new(path)?)?;
    let uid = rustix::process::getuid();
    if uid.is_root() || net::sockopt::socket_peercred(&fd)?.uid != uid
        || (matches!(protocol, Protocol::Outputs(_)) && uid != rustix::process::geteuid()) {
        return Err(std::io::ErrorKind::PermissionDenied.into());
    }
    Ok(fd.into())
}

#[cfg(all(feature = "panel-compat", target_os = "linux"))]
fn request(path: &Path, message: &str, protocol: Protocol, start: Instant) -> std::io::Result<Receipt> {
    let stream = match connect_local(path, protocol) {
        Err(_) if matches!(protocol, Protocol::Outputs(_)) => return Ok(Receipt::NotSent),
        result => result?,
    };
    send_request(stream, message, protocol, start)
}

#[cfg(all(feature = "panel-compat", target_os = "linux"))]
fn send_request(mut stream: std::os::unix::net::UnixStream, message: &str, protocol: Protocol,
                start: Instant) -> std::io::Result<Receipt> {
    use std::io::Write;
    use std::net::Shutdown;
    let setup = stream.set_nonblocking(false).and_then(|_| stream.set_write_timeout(Some(PREVIEW_WINDOW)));
    if let Protocol::Outputs(deadline) = protocol {
        if setup.is_err() || start.elapsed() >= PREVIEW_WINDOW || !twin_mkii::fresh_dispatch(deadline) {
            return Ok(Receipt::NotSent);
        }
    } else if start.elapsed() >= PREVIEW_WINDOW {
        return Ok(Receipt::Unknown);
    }
    setup?;
    // From write_all onward any error may mean partial delivery.
    stream.write_all(format!("{message}\n").as_bytes())?;
    stream.shutdown(Shutdown::Write)?;
    let limit = match protocol {
        Protocol::Outputs(deadline) => Duration::from_nanos(deadline.saturating_sub(twin_mkii::boot_ns()).max(0) as u64)
            + start.elapsed(),
        _ => LIMIT,
    };
    read_receipt(stream, message, protocol, start, limit)
}

#[cfg(all(feature = "panel-compat", target_os = "linux"))]
fn read_receipt(mut stream: std::os::unix::net::UnixStream, message: &str, protocol: Protocol,
                start: Instant, limit: Duration) -> std::io::Result<Receipt> {
    use std::io::{Error, ErrorKind, Read};
    let mut reply = [0; 128];
    let runtime = protocol != Protocol::Supervised;
    let verb = if runtime { "applied" } else { "verified" };
    let expected = format!("{verb} {message}\n");
    let declined = format!("declined {message}\n");
    let mut used = 0;
    while used < reply.len() {
        let left = limit.checked_sub(start.elapsed()).filter(|d| !d.is_zero())
            .ok_or_else(|| Error::from(ErrorKind::TimedOut))?;
        stream.set_read_timeout(Some(left))?;
        let n = match stream.read(&mut reply[used..]) {
            Err(err) if err.kind() == ErrorKind::Interrupted => continue,
            other => other?,
        };
        if n == 0 {
            return Ok(if let Protocol::Outputs(deadline) = protocol {
                if twin_mkii::boot_ns() >= deadline {
                    Receipt::Unknown
                } else {
                    twin_mkii::output_receipt(&reply[..used], message)
                }
            } else if &reply[..used] == expected.as_bytes() {
                Receipt::Confirmed
            } else if runtime && &reply[..used] == declined.as_bytes() {
                Receipt::Declined
            } else if runtime && &reply[..used] == format!("changed {message}\n").as_bytes() {
                Receipt::Changed
            } else {
                Receipt::Unknown
            });
        }
        used += n;
    }
    Ok(Receipt::Unknown)
}

struct Pending {
    offer: Offer,
    start: Instant,
    result: Receiver<Receipt>,
    received: Option<Receipt>,
    // The owner withdraws its entire grant while checking the hardware.
    // Keep only enough context to start a local, independent knob gesture.
    preview_grant: Option<String>,
}

pub(crate) struct Client {
    socket: PathBuf,
    request: fn(&Path, &str, Protocol, Instant) -> std::io::Result<Receipt>,
    generation: Option<u64>,
    desktop_session: Option<u64>,
    pending: Option<Pending>,
    verified: Option<Offer>,
    failed: bool,
    failed_phantom: bool,
    ended: bool,
    drag: Option<(ControlId, u8)>,
    turn: Option<twin_mkii::Turn>,
    consumed: Option<(String, Receipt)>,
    // The observer can deliver the next grant before the socket receipt.
    // Keep the result visible independently of control availability.
    notice: Option<(Instant, &'static str)>,
    // For paint only. No tokens or command targets survive in this list.
    recent: Option<(Instant, Vec<PanelControl>)>,
}

impl EngineMixer {
    #[cfg(all(feature = "panel-compat", target_os = "linux"))]
    pub fn with_monitor_socket(mut self, socket: Option<PathBuf>) -> Self {
        if self.panel_only {
            self.monitor_client = socket.filter(|p| p.is_absolute()).map(|socket| Client {
                socket, request, generation: None, desktop_session: None, pending: None, verified: None,
                failed: false, failed_phantom: false, ended: false, drag: None, turn: None, consumed: None, notice: None, recent: None,
            });
        }
        self
    }

    fn panel_mon(&self) -> Option<(u8, bool)> {
        let m = self.store.topology().monitor.as_ref()?;
        let level = ua_engine::tapers::monitor::hw_from_db_exact(self.panel_number(&m.level_db())?)?;
        Some((level, self.panel_flag(&m.mute())?))
    }

    fn current_offer(&self) -> Option<Offer> {
        let client = self.monitor_client.as_ref()?;
        if self.desktop.is_some() || client.pending.is_some() || client.failed || client.ended {
            return None;
        }
        let text = self.twin_grant(OFFER)?;
        if client.verified.as_ref().is_some_and(|o| o.message == text) {
            return None;
        }
        let offer = parse(text, self.panel_mon()?)?;
        if let Control::DirectMonitor(on) = offer.id.control {
            let current = self.panel_input_monitor(offer.input?)?;
            if current == on {
                return None;
            }
        }
        Some(offer)
    }

    /// Only the mixer can report these choices. Neither the preamp nor
    /// the actual DSP send alone identifies a muted monitor mix.
    pub fn panel_input_mix(&self, index: usize) -> Option<(bool, bool)> {
        if !self.panel_live() { return None; }
        let flag = |name| {
            let path = format!("/devices/0/inputs/{index}/{name}");
            let prop = self.store.property(&path)?;
            if prop.extra.get("panel_session")?.as_bool() != Some(true) { return None; }
            let ua_engine::Value::Bool(v) = prop.value.as_ref()? else { return None };
            Some(*v)
        };
        Some((flag("InputMonitoring")?, flag("MonitorMute")?))
    }

    pub fn panel_input_action(&self, index: usize) -> Option<ControlId> {
        self.panel_control(PanelControl::Direct(index)).or_else(|| {
            self.current_offer().filter(|o| o.input == Some(index)).map(|o| o.id)
        })
    }

    pub fn panel_monitor_action(&self) -> Option<(ControlId, &'static str)> {
        self.current_offer().filter(|o| o.input.is_none()).map(|o| (o.id, o.label))
    }

    fn monitor_capable(&self) -> bool {
        self.runtime_property().is_some() || self.twin_grant(OFFER).is_some()
    }

    pub fn panel_runtime(&self) -> bool {
        self.monitor_client.is_some() && self.runtime_property().is_some()
    }

    pub fn panel_preview(&self, kind: PanelControl) -> Option<f64> {
        if let Some(peer) = &self.local_panel { return peer.preview(kind); }
        self.desktop_preview(kind)
    }

    pub fn panel_turning(&self, kind: PanelControl) -> bool {
        if let Some(peer) = &self.local_panel { return peer.turning(kind); }
        self.desktop_turning(kind)
    }

    pub fn panel_change_pending(&self) -> bool {
        if let Some(peer) = &self.local_panel { return peer.pending(); }
        self.monitor_client.as_ref().is_some_and(|c| c.pending.is_some()
            || c.turn.as_ref().is_some_and(|t| t.released))
    }

    pub fn panel_controls_ready(&self) -> bool {
        if let Some(peer) = &self.local_panel {
            return !peer.pending() && self.local_control(PanelControl::Mute).is_some();
        }
        self.panel_live() && !self.panel_change_pending() && self.has_runtime_control()
    }

    /// Keep a normal control's colour while the owner withdraws the whole
    /// panel for a single edit. Only panel_control() returns an actionable id.
    pub fn panel_was_enabled(&self, kind: PanelControl) -> bool {
        if let Some(peer) = &self.local_panel { return peer.was_enabled(kind); }
        self.monitor_client.as_ref().and_then(|c| c.recent.as_ref())
            .is_some_and(|(start, controls)| start.elapsed() < PREVIEW_WINDOW && controls.contains(&kind))
    }

    pub fn panel_phantom_warning(&self) -> bool {
        self.monitor_client.as_ref().is_some_and(|c| c.failed_phantom
            || matches!(c.notice, Some((_, PHANTOM_OFF_DECLINED))))
    }

    pub fn panel_monitor_status(&self) -> Option<&'static str> {
        let client = self.monitor_client.as_ref()?;
        if !client.failed && !client.ended && (!self.panel_live() || !self.monitor_capable()) {
            return None;
        }
        if self.runtime_property().is_some() {
            return Some(if client.failed {
                "Change unconfirmed"
            } else if client.ended {
                "Controls unavailable"
            } else if client.pending.is_some() {
                "Checking readback…"
            } else if let Some((_, message)) = client.notice {
                message
            } else if self.has_runtime_control() {
                "Mixer ready"
            } else {
                "Hardware read only"
            });
        }
        Some(if client.failed {
            "Change unconfirmed"
        } else if client.ended {
            "Supervised session ended"
        } else if client.pending.as_ref().is_some_and(|p| matches!(p.offer.id.control, Control::DirectMonitor(_))) {
            "Checking input monitor…"
        } else if client.pending.is_some() {
            "Checking readback and external audio…"
        } else if let Some(offer) = self.current_offer().filter(|o| o.input.is_some()) {
            offer.label
        } else if let Some((index, Control::DirectMonitor(on))) = client.verified.as_ref()
            .and_then(|o| Some((o.input?, &o.id.control))) {
            if self.panel_input_monitor(index) == Some(*on) {
                "Driver confirmed input monitor"
            } else {
                "Checking input monitor…"
            }
        } else if client.verified.as_ref().is_some_and(|o| Some(o.target) == self.panel_mon()) {
            "Verified on the panel and external recorder"
        } else {
            "Waiting for a supervised change"
        })
    }

    pub(crate) fn apply_monitor(&mut self, action: &Action) {
        let offer = if self.runtime_property().is_some() {
            self.runtime_offer(action)
        } else {
            self.current_offer().filter(|o| matches!(action, Action::Tap(id) if o.id == *id))
        };
        if let Some(offer) = offer { self.dispatch_monitor(offer); }
    }

    fn dispatch_monitor(&mut self, offer: Offer) {
        let painted = (offer.outputs.is_some() || (offer.desktop3 && self.desktop.is_some()))
            .then(|| self.available_controls());
        let preview_grant = self.runtime_property().filter(|_| offer.physical_control()).map(str::to_owned);
        let client = self.monitor_client.as_mut().unwrap();
        if client.pending.is_some() { return; }
        let start = Instant::now();
        let (sender, result) = mpsc::channel();
        let socket = client.socket.clone();
        let request = client.request;
        let message = offer.message.clone();
        let protocol = if let Some(output) = &offer.outputs {
            Protocol::Outputs(output.deadline)
        } else if offer.runtime.is_some() {
            Protocol::Runtime
        } else {
            Protocol::Supervised
        };
        let worker = std::thread::Builder::new().name("panel-monitor".into()).spawn(move || {
            let _ = sender.send(request(&socket, &message, protocol, start).unwrap_or(Receipt::Unknown));
        });
        if worker.is_err() {
            client.failed = true;
            return;
        }
        client.consumed = None;
        client.notice = None;
        client.recent = painted.map(|keys| (start, keys));
        client.generation = self.store.connection().map(|c| c.generation());
        client.pending = Some(Pending { offer, start, result, received: None, preview_grant });
    }

    pub(crate) fn poll_monitor(&mut self) -> bool {
        if self.monitor_client.is_none() {
            return false;
        }
        let expired = self.monitor_client.as_mut().and_then(|c| c.pending.as_mut()).is_some_and(|p| {
            p.start.elapsed() >= PREVIEW_WINDOW && p.preview_grant.take().is_some()
        });
        let stale_drag = self.monitor_client.as_ref().and_then(|c| c.drag.as_ref())
            .is_some_and(|(id, _)| !self.current_drag(id));
        if stale_drag { self.cancel_panel_preview(); }
        let live = self.panel_mon().filter(|_| self.monitor_capable());
        let confirmed = self.poll_readback();
        let generation = self.store.connection().map(|c| c.generation());
        let session = self.desktop.as_ref().and_then(|d| d.control_session())
            .filter(|_| self.runtime_property().is_some() && live.is_some());
        let client = self.monitor_client.as_mut().unwrap();
        let changed = client.poll(live, generation, confirmed);
        // Receipts and grants arrive on different connections. Clear the
        // old colours on a fresh grant, a real problem, or loss of the owner.
        let refreshed = client.recent.as_ref().is_some_and(|(start, _)| {
            start.elapsed() >= PREVIEW_WINDOW || client.failed || client.ended
                || (session.is_none() && !client.pending.as_ref().is_some_and(|p| p.offer.outputs.is_some()))
                || session != client.desktop_session
                || (client.pending.is_none() && !matches!(client.consumed, Some((_, Receipt::Confirmed))))
        });
        let renewed = client.recent.is_some() && client.pending.is_none() && self.has_runtime_control();
        let client = self.monitor_client.as_mut().unwrap();
        if refreshed || renewed { client.recent = None; }
        if let (Some(session), Some(generation)) = (session, generation) {
            if client.adopt_session(session, generation) { return true; }
        } else if self.desktop.is_none() && client.generation.is_none() && live.is_some() {
            client.generation = generation;
        }
        let turn = self.advance_turn();
        changed || stale_drag || expired || refreshed || renewed || turn
    }
}

impl Client {
    /// A desktop window can outlive a session. Require both a new owner
    /// session and a new observer connection. Never replay a previous action
    /// or unlock a connection with an unknown outcome.
    fn adopt_session(&mut self, session: u64, generation: u64) -> bool {
        if self.failed || self.pending.is_some() { return false; }
        if let Some(previous) = self.generation {
            if !self.ended || generation <= previous || !self.desktop_session.is_some_and(|s| session > s) {
                return false;
            }
        }
        self.generation = Some(generation);
        self.desktop_session = Some(session);
        self.ended = false;
        self.verified = None;
        self.consumed = None;
        self.notice = None;
        self.recent = None;
        self.drag = None;
        self.turn = None;
        true
    }

    fn poll(&mut self, live: Option<(u8, bool)>, generation: Option<u64>, confirmed: bool) -> bool {
        let changed = self.poll_receipt(live, generation, confirmed);
        // A preview begun during someone else's pending change never
        // becomes a live turn, even if the pointer is still held.
        if changed { self.drag = None; }
        let expired = self.notice.take_if(|(at, _)| at.elapsed() >= Duration::from_secs(2));
        changed || expired.is_some()
    }

    fn fail_pending(&mut self) {
        self.failed_phantom = self.pending.take().is_some_and(|p|
            matches!(p.offer.runtime, Some((PanelControl::Phantom(_), _))));
        self.failed = true;
    }

    fn poll_receipt(&mut self, live: Option<(u8, bool)>, generation: Option<u64>, confirmed: bool) -> bool {
        if self.failed || self.ended {
            return false;
        }
        if self.generation.is_some() && (live.is_none() || generation != self.generation) {
            if self.pending.is_some() { self.fail_pending(); } else { self.ended = true; }
            self.verified = None;
            return true;
        }
        // A later physical change ends the verification. Returning to the
        // same setting by hand does not re-establish the external proof.
        if self.verified.as_ref().is_some_and(|o| Some(o.target) != live) {
            self.verified = None;
            if self.pending.is_none() {
                return true;
            }
        }
        let Some(p) = &mut self.pending else { return false };
        // Drain first. The worker checked the deadline at EOF, but the UI
        // can wake later. An expired or superseded success ends this turn.
        let result = match p.received {
            Some(receipt) => Some(receipt),
            None => match p.result.try_recv() {
                Ok(receipt) => Some(receipt),
                Err(TryRecvError::Disconnected) => Some(Receipt::Unknown),
                Err(TryRecvError::Empty) => None,
            }
        };
        let output = p.offer.outputs.as_ref();
        let expired = output.map_or_else(|| p.start.elapsed() > LIMIT, |o| twin_mkii::boot_ns() >= o.deadline);
        let result = match result {
            Some(Receipt::Applied(_)) if output.is_some_and(|o| o.conflict || expired) => Some(Receipt::Changed),
            other => other,
        };
        match result {
            Some(Receipt::NotSent) if output.is_some() => {
                self.notice = Some((Instant::now(), "Change not sent"));
                self.turn = None;
                self.pending = None;
                return true;
            }
            Some(receipt @ (Receipt::Declined | Receipt::Changed))
                if p.offer.runtime.is_some() && (output.is_some() || !expired)
                    && (receipt == Receipt::Declined || p.offer.physical_control() || output.is_some()) => {
                // A fresh user gesture with a new token is required. Never retry.
                self.consumed = p.offer.message.split_once(' ')
                    .map(|(token, _)| (token.to_owned(), receipt));
                self.notice = Some((Instant::now(), if receipt == Receipt::Changed {
                    "Setting changed again"
                } else if matches!(p.offer.runtime, Some((PanelControl::Phantom(_), 0))) {
                    PHANTOM_OFF_DECLINED
                } else {
                    "Change declined"
                }));
                if output.is_some() { self.turn = None; }
                self.pending = None;
                return true;
            }
            Some(Receipt::Confirmed) if output.is_none() && !expired => p.received = result,
            Some(Receipt::Applied(_)) if output.is_some() && !expired => p.received = result,
            None if !expired => return false,
            _ => {
                self.fail_pending();
                return true;
            }
        }
        // The observer does not attach a nonce to samples. An earlier
        // transient match cannot be attributed to this receipt.
        // Runtime receipts use the commanded field's readback. A physical
        // MON turn in the meantime is independent of an input edit.
        if let Some(receipt) = p.received
            && confirmed && (p.offer.runtime.is_some() || Some(p.offer.target) == live) {
            if p.offer.runtime.is_some() {
                self.consumed = p.offer.message.split_once(' ')
                    .map(|(token, _)| (token.to_owned(), receipt));
            }
            // The runtime has a typed receipt, never external recorder proof.
            self.verified = self.pending.take().map(|p| p.offer).filter(|o| o.runtime.is_none());
            return true;
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_a_current_finite_offer_can_be_pressed() {
        let id = "0123456789abcdef0123456789abcdef";
        let down = format!("{id} 148 0 136 0");
        for value in ["direct on", "direct 0 on", "direct 3 off", "direct 1 yes"] {
            assert!(parse(&format!("{id} {value}"), (0, true)).is_none());
        }
        let enable = format!("{id} direct 2 on");
        assert_eq!(parse(&enable, (0, true)).unwrap().input, Some(1));
        assert!(parse(&enable, (0, false)).is_none());
        assert!(parse(&enable, (1, true)).is_none());
        assert!(parse(&down, (148, false)).is_some());
        assert!(parse(&down, (136, false)).is_none());
        assert!(parse(&down, (148, true)).is_none());
        assert!(parse(&format!("{id} 136 0 136 1"), (136, false)).is_some());
        assert!(parse(&format!("{id} 136 1 136 0"), (136, true)).is_some());
        assert!(parse(&format!("{id} 136 0 148 0"), (136, false)).is_some());
        for v in ["148 0 149 0", "148 0 136 1", "148 0 136 0\n", "148 0 0 0"] {
            assert!(parse(&format!("{id} {v}"), (148, false)).is_none());
        }
        assert!(parse(&down[1..], (148, false)).is_none());
        let next = parse(&down.replace('a', "c"), (148, false)).unwrap();
        assert_ne!(parse(&down, (148, false)).unwrap().id, next.id);
    }

    fn pending() -> (Client, mpsc::Sender<Receipt>) {
        let (sender, result) = mpsc::channel();
        let offer = parse("0123456789abcdef0123456789abcdef 148 0 136 0", (148, false)).unwrap();
        let request = Pending { offer, start: Instant::now(), result, received: None, preview_grant: None };
        (Client { socket: PathBuf::new(), request: |_, _, _, _| unreachable!(), generation: Some(5), desktop_session: None, pending: Some(request),
                  verified: None, failed: false, failed_phantom: false, ended: false, drag: None, turn: None, consumed: None,
                  notice: None, recent: None }, sender)
    }

    #[test]
    fn phantom_waits_for_receipt_and_readback_and_flags_ambiguous_failures() {
        let live = Some((0, true));
        for receipt in [Receipt::Confirmed, Receipt::Declined, Receipt::Unknown, Receipt::Changed] {
            let (mut client, sender) = pending();
            client.pending.as_mut().unwrap().offer.runtime = Some((PanelControl::Phantom(0), 1));
            assert!(!client.poll(live, Some(5), true));
            sender.send(receipt).unwrap();
            if receipt == Receipt::Confirmed {
                assert!(!client.poll(live, Some(5), false));
            }
            assert!(client.poll(live, Some(5), true));
            assert_eq!(client.failed_phantom, matches!(receipt, Receipt::Unknown | Receipt::Changed));
        }
        let (mut client, sender) = pending();
        client.pending.as_mut().unwrap().offer.runtime = Some((PanelControl::Phantom(1), 0));
        sender.send(Receipt::Declined).unwrap();
        assert!(client.poll(live, Some(5), true));
        assert!(matches!(client.notice, Some((_, PHANTOM_OFF_DECLINED))));
        assert!(!client.failed_phantom && !client.failed);
        let (mut client, _sender) = pending();
        client.pending.as_mut().unwrap().offer.runtime = Some((PanelControl::Phantom(1), 0));
        assert!(client.poll(None, None, false));
        assert!(client.failed_phantom);
    }

    #[test]
    fn every_receipt_drops_a_held_preview_and_consumes_the_old_grant() {
        for receipt in [Receipt::Confirmed, Receipt::Declined, Receipt::Changed, Receipt::Unknown] {
            let (mut client, sender) = pending();
            let p = client.pending.as_mut().unwrap();
            p.offer.runtime = Some((PanelControl::Level, 136));
            p.offer.desktop3 = true;
            client.drag = Some((ControlId { strip: "panel-~preview-hp".into(), control: Control::MonitorLevel }, 90));
            assert!(!client.poll(Some((136, false)), Some(5), true));
            assert!(client.drag.is_some());
            sender.send(receipt).unwrap();
            assert!(client.poll(Some((136, false)), Some(5), true));
            assert!(client.drag.is_none());
            if receipt == Receipt::Unknown {
                assert!(client.failed);
            } else {
                assert_eq!(client.consumed, Some(("0123456789abcdef0123456789abcdef".into(), receipt)));
            }
        }
    }

    #[test]
    fn both_live_target_and_receipt_are_required() {
        let before = Some((148, false));
        let after = Some((136, false));
        let (mut client, sender) = pending();
        sender.send(Receipt::Confirmed).unwrap();
        assert!(!client.poll(before, Some(5), true));
        assert!(client.verified.is_none());
        assert!(client.poll(after, Some(5), true));
        assert!(client.verified.is_some());
        assert!(client.poll(before, Some(5), true));
        assert!(!client.poll(after, Some(5), true));
        assert!(client.verified.is_none());
        assert!(client.poll(None, None, true));
        assert!(client.ended && !client.failed);

        let (mut client, _sender) = pending();
        assert!(!client.poll(after, Some(5), true));
        assert!(client.verified.is_none());
        client.pending.as_mut().unwrap().start = Instant::now() - LIMIT;
        assert!(client.poll(after, Some(5), true));
        assert!(client.failed && client.verified.is_none());
    }

    #[test]
    fn runtime_needs_its_own_readback_after_an_unrelated_knob_turn() {
        let (mut client, sender) = pending();
        client.pending.as_mut().unwrap().offer.runtime = Some((PanelControl::InputMute(0), 1));
        sender.send(Receipt::Confirmed).unwrap();
        assert!(!client.poll(Some((88, true)), Some(5), false));
        assert!(client.poll(Some((87, true)), Some(5), true));
        assert!(!client.failed && client.pending.is_none() && client.verified.is_none());
    }

    #[test]
    fn pending_disconnect_or_replacement_is_an_unknown_outcome() {
        for (live, generation) in [(None, None), (Some((136, false)), Some(6))] {
            let (mut client, sender) = pending();
            sender.send(Receipt::Confirmed).unwrap();
            assert!(client.poll(live, generation, true));
            assert!(client.failed && !client.ended && client.verified.is_none());
            assert!(!client.poll(Some((136, false)), Some(5), true));
        }
    }

    #[test]
    fn desktop_reconnect_requires_a_distinct_session_and_observer_and_no_uncertain_operation() {
        let (mut client, _) = pending();
        client.desktop_session = Some(2);
        client.pending = None;
        assert!(!client.adopt_session(3, 6));
        assert!(client.poll(None, None, false));
        assert!(client.ended);
        assert!(!client.adopt_session(2, 6));
        assert!(!client.adopt_session(3, 5));
        assert!(client.adopt_session(3, 6));
        assert!(!client.ended && !client.failed && client.pending.is_none());
        let (mut client, _) = pending();
        client.desktop_session = Some(2);
        assert!(client.poll(None, None, false));
        assert!(client.failed);
        assert!(!client.adopt_session(3, 6));
    }

    #[test]
    fn runtime_needs_matching_readback_and_never_grants_external_verification() {
        let (mut client, sender) = pending();
        client.pending.as_mut().unwrap().offer.runtime = Some((PanelControl::LowCut(0), 1));
        assert!(!client.poll(Some((136, false)), Some(5), true));
        sender.send(Receipt::Confirmed).unwrap();
        assert!(!client.poll(Some((136, false)), Some(5), false));
        assert!(client.pending.is_some());
        assert!(client.poll(Some((136, false)), Some(5), true));
        assert!(client.pending.is_none() && client.verified.is_none());
    }

    #[cfg(all(feature = "panel-compat", target_os = "linux"))]
    #[test]
    fn runtime_decline_is_exact_and_distinct_from_an_ambiguous_result() {
        use std::io::Write;
        use std::os::unix::net::UnixStream;
        let message = "0123456789abcdef0123456789abcdef mute 1";
        for (verb, runtime, expected) in [
            ("declined", true, Receipt::Declined),
            ("declined", false, Receipt::Unknown),
            ("changed", true, Receipt::Changed),
            ("changed", false, Receipt::Unknown),
            ("applied", true, Receipt::Confirmed),
            ("verified", true, Receipt::Unknown),
            ("applied", false, Receipt::Unknown),
        ] {
            let (client, mut server) = UnixStream::pair().unwrap();
            writeln!(server, "{verb} {message}").unwrap();
            drop(server);
            let protocol = if runtime { Protocol::Runtime } else { Protocol::Supervised };
            assert_eq!(read_receipt(client, message, protocol, Instant::now(), LIMIT).unwrap(), expected);
        }
        let (mut client, sender) = pending();
        let offer = &mut client.pending.as_mut().unwrap().offer;
        offer.message = message.into();
        offer.runtime = Some((PanelControl::Mute, 1));
        sender.send(Receipt::Declined).unwrap();
        assert!(client.poll(Some((148, false)), Some(5), false));
        assert!(!client.failed && !client.ended && client.pending.is_none());
        assert_eq!(client.consumed, Some((message[..32].to_owned(), Receipt::Declined)));
        let (at, message) = client.notice.as_mut().unwrap();
        assert_eq!(*message, "Change declined");
        *at -= Duration::from_secs(3);
        client.drag = Some((ControlId { strip: "panel-hp".into(), control: Control::MonitorLevel }, 90));
        assert!(client.poll(Some((148, false)), Some(5), false));
        assert!(client.notice.is_none() && client.consumed.is_some() && client.drag.is_some());
        assert!(!client.poll(Some((148, false)), Some(5), false));
    }

    #[test]
    fn only_a_normal_desktop_receipt_can_report_a_subsequent_knob_turn() {
        for desktop3 in [true, false] {
            let (mut client, sender) = pending();
            let offer = &mut client.pending.as_mut().unwrap().offer;
            offer.runtime = Some((PanelControl::Level, 121));
            offer.desktop3 = desktop3;
            sender.send(Receipt::Changed).unwrap();
            assert!(client.poll(Some((120, false)), Some(5), false));
            assert!(client.pending.is_none() && client.verified.is_none());
            assert_eq!(client.failed, !desktop3);
            assert_eq!(client.notice.map(|(_, msg)| msg), desktop3.then_some("Setting changed again"));
            assert_eq!(client.consumed.map(|(_, reply)| reply), desktop3.then_some(Receipt::Changed));
        }
        let (mut client, sender) = pending();
        let offer = &mut client.pending.as_mut().unwrap().offer;
        offer.runtime = Some((PanelControl::InputMonitoring(0), 1));
        offer.desktop3 = true;
        sender.send(Receipt::Changed).unwrap();
        assert!(client.poll(Some((148, false)), Some(5), false));
        assert!(client.failed && client.consumed.is_none());
    }

    #[cfg(all(feature = "panel-compat", target_os = "linux"))]
    #[test]
    fn require_exact_reply_and_eof_before_deadline() {
        use std::io::Write;
        use std::os::unix::net::UnixStream;
        let message = "0123456789abcdef0123456789abcdef 148 0 136 0";
        let good = format!("verified {message}\n");
        for reply in [good.trim().to_owned(), good.replace('a', "c"), good.repeat(3), good.clone()] {
            let (client, mut server) = UnixStream::pair().unwrap();
            server.write_all(reply.as_bytes()).unwrap();
            drop(server);
            let receipt = read_receipt(client, message, Protocol::Supervised, Instant::now(), LIMIT).unwrap();
            assert_eq!(receipt == Receipt::Confirmed, reply == good);
        }
        let (client, mut server) = UnixStream::pair().unwrap();
        server.write_all(good.as_bytes()).unwrap();
        assert!(read_receipt(client, message, Protocol::Supervised, Instant::now(), Duration::from_millis(50)).is_err());
    }
}
