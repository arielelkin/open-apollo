//! One explicit local MON operation at a time. Never use the engine SET
//! path. Neither an acknowledgement nor an offer is a new knob reading.
use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::time::{Duration, Instant};

use rack::{Action, Control, ControlId};

use crate::EngineMixer;

const OFFER: &str = "/devices/0/PanelMonitorOffer";
const LIMIT: Duration = Duration::from_secs(13);

#[derive(Debug)]
struct Offer {
    message: String,
    id: ControlId,
    target: (u8, bool),
    label: &'static str,
    input: Option<usize>,
}

fn parse(message: &str, current: (u8, bool)) -> Option<Offer> {
    let (nonce, values) = message.split_once(' ')?;
    if nonce.len() != 32 || !nonce.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c)) {
        return None;
    }
    // The local supervisor offers one exact change. Switching direct
    // monitoring never changes MON and requires mute at minimum.
    let parked = (0, true);
    let (old, target, control, label, input) = match values {
        "direct 1 on" => (parked, parked, Control::DirectMonitor(true), "Input 1 monitor", Some(0)),
        "direct 2 on" => (parked, parked, Control::DirectMonitor(true), "Input 2 monitor", Some(1)),
        "direct 1 off" => (parked, parked, Control::DirectMonitor(false), "Input 1 monitor", Some(0)),
        "direct 2 off" => (parked, parked, Control::DirectMonitor(false), "Input 2 monitor", Some(1)),
        "148 0 136 0" => ((148, false), (136, false), Control::MonitorLevel, "Set MON to −28 dB", None),
        "136 0 136 1" => ((136, false), (136, true), Control::MonitorMute, "Mute MON", None),
        "136 1 136 0" => ((136, true), (136, false), Control::MonitorMute, "Unmute MON", None),
        "136 0 148 0" => ((136, false), (148, false), Control::MonitorLevel, "Restore MON to −22 dB", None),
        _ => return None,
    };
    (current == old).then(|| Offer {
        message: message.to_owned(),
        id: ControlId { strip: format!("panel-{nonce}").into(), control },
        target,
        label,
        input,
    })
}

#[cfg(target_os = "linux")]
fn request(path: &Path, message: &str, start: Instant) -> std::io::Result<bool> {
    use std::io::Write;
    use std::net::Shutdown;
    use std::os::unix::net::UnixStream;
    use rustix::net::{self, AddressFamily, SocketAddrUnix, SocketFlags, SocketType};

    let fd = net::socket_with(AddressFamily::UNIX, SocketType::STREAM,
                              SocketFlags::CLOEXEC | SocketFlags::NONBLOCK, None)?;
    net::connect(&fd, &SocketAddrUnix::new(path)?)?;
    let uid = rustix::process::getuid();
    if uid.is_root() || net::sockopt::socket_peercred(&fd)?.uid != uid {
        return Ok(false);
    }
    let mut stream = UnixStream::from(fd);
    if start.elapsed() >= Duration::from_millis(500) {
        return Ok(false);
    }
    stream.set_nonblocking(false)?;
    stream.set_write_timeout(Some(Duration::from_millis(500)))?;
    stream.write_all(format!("{message}\n").as_bytes())?;
    stream.shutdown(Shutdown::Write)?;
    read_receipt(stream, message, start, LIMIT)
}

#[cfg(target_os = "linux")]
fn read_receipt(mut stream: std::os::unix::net::UnixStream, message: &str,
                start: Instant, limit: Duration) -> std::io::Result<bool> {
    use std::io::{Error, ErrorKind, Read};
    let expected = format!("verified {message}\n");
    let mut reply = [0; 96];
    let mut used = 0;
    while used <= expected.len() {
        let left = limit.checked_sub(start.elapsed()).filter(|d| !d.is_zero())
            .ok_or_else(|| Error::from(ErrorKind::TimedOut))?;
        stream.set_read_timeout(Some(left))?;
        let n = match stream.read(&mut reply[used..]) {
            Err(err) if err.kind() == ErrorKind::Interrupted => continue,
            other => other?,
        };
        if n == 0 {
            return Ok(&reply[..used] == expected.as_bytes());
        }
        used += n;
    }
    Ok(false)
}

#[cfg(not(target_os = "linux"))]
fn request(_: &Path, _: &str, _: Instant) -> std::io::Result<bool> {
    Ok(false)
}

struct Pending {
    offer: Offer,
    start: Instant,
    result: Receiver<bool>,
    received: bool,
}

pub(crate) struct Client {
    socket: PathBuf,
    generation: Option<u64>,
    pending: Option<Pending>,
    verified: Option<Offer>,
    failed: bool,
    ended: bool,
}

impl EngineMixer {
    pub fn with_monitor_socket(mut self, socket: Option<PathBuf>) -> Self {
        if cfg!(target_os = "linux") && self.panel_only {
            self.monitor_client = socket.filter(|p| p.is_absolute()).map(|socket| Client {
                socket, generation: None, pending: None, verified: None, failed: false, ended: false,
            });
        }
        self
    }

    fn panel_mon(&self) -> Option<(u8, bool)> {
        let m = self.store.topology().monitor.as_ref()?;
        let db = self.panel_value(&m.level_db())?.as_f64()?;
        let raw = 192.0 + 2.0 * db;
        let mute = self.panel_value(&m.mute())?.as_bool()?;
        (raw.fract() == 0.0 && (0.0..=192.0).contains(&raw)).then_some((raw as u8, mute))
    }

    fn current_offer(&self) -> Option<Offer> {
        let client = self.monitor_client.as_ref()?;
        if client.pending.is_some() || client.failed || client.ended {
            return None;
        }
        let property = self.store.property(OFFER)?;
        if property.extra.get("panel_control")?.as_bool() != Some(true) {
            return None;
        }
        let text = property.value.as_ref()?.as_str()?;
        if client.verified.as_ref().is_some_and(|o| o.message == text) {
            return None;
        }
        let offer = parse(text, self.panel_mon()?)?;
        if let Control::DirectMonitor(on) = offer.id.control {
            let current = self.panel_input_monitor(offer.input?)?;
            if current != if on { "off" } else { "on" } {
                return None;
            }
        }
        Some(offer)
    }

    pub fn panel_input_monitor(&self, index: usize) -> Option<&str> {
        self.panel_value(&format!("/devices/0/inputs/{index}/DirectMonitor"))?.as_str()
    }

    pub fn panel_input_action(&self, index: usize) -> Option<ControlId> {
        self.current_offer().filter(|o| o.input == Some(index)).map(|o| o.id)
    }

    pub fn panel_monitor_action(&self) -> Option<(ControlId, &'static str)> {
        self.current_offer().filter(|o| o.input.is_none()).map(|o| (o.id, o.label))
    }

    fn monitor_capable(&self) -> bool {
        self.store.property(OFFER)
            .and_then(|p| p.extra.get("panel_control"))
            .and_then(|v| v.as_bool()) == Some(true)
    }

    pub fn panel_monitor_status(&self) -> Option<&'static str> {
        let client = self.monitor_client.as_ref()?;
        if !client.failed && !client.ended && (!self.panel_live() || !self.monitor_capable()) {
            return None;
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
            if self.panel_input_monitor(index) == Some(if *on { "on" } else { "off" }) {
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
        let Action::Tap(id) = action else { return };
        let Some(offer) = self.current_offer().filter(|o| &o.id == id) else { return };
        let client = self.monitor_client.as_mut().unwrap();
        let start = Instant::now();
        let (sender, result) = mpsc::channel();
        let socket = client.socket.clone();
        let message = offer.message.clone();
        let worker = std::thread::Builder::new().name("panel-monitor".into()).spawn(move || {
            let _ = sender.send(request(&socket, &message, start).unwrap_or(false));
        });
        if worker.is_err() {
            client.failed = true;
            return;
        }
        client.generation = self.store.connection().map(|c| c.generation());
        client.pending = Some(Pending { offer, start, result, received: false });
    }

    pub(crate) fn poll_monitor(&mut self) -> bool {
        if self.monitor_client.is_none() {
            return false;
        }
        let live = self.panel_mon().filter(|_| self.monitor_capable());
        let generation = self.store.connection().map(|c| c.generation());
        let client = self.monitor_client.as_mut().unwrap();
        if client.generation.is_none() && live.is_some() {
            client.generation = generation;
        }
        client.poll(live, generation)
    }
}

impl Client {
    fn poll(&mut self, live: Option<(u8, bool)>, generation: Option<u64>) -> bool {
        if self.failed || self.ended {
            return false;
        }
        if self.generation.is_some() && (live.is_none() || generation != self.generation) {
            self.failed = self.pending.take().is_some();
            self.ended = !self.failed;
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
        if !p.received {
            match p.result.try_recv() {
                Ok(true) => p.received = true,
                Ok(false) | Err(TryRecvError::Disconnected) => self.failed = true,
                Err(TryRecvError::Empty) => (),
            }
        }
        if self.failed || p.start.elapsed() > LIMIT {
            self.failed = true;
            self.pending = None;
            return true;
        }
        if p.received && Some(p.offer.target) == live {
            self.verified = self.pending.take().map(|p| p.offer);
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

    fn pending() -> (Client, mpsc::Sender<bool>) {
        let (sender, result) = mpsc::channel();
        let offer = parse("0123456789abcdef0123456789abcdef 148 0 136 0", (148, false)).unwrap();
        let request = Pending { offer, start: Instant::now(), result, received: false };
        (Client { socket: PathBuf::new(), generation: Some(5), pending: Some(request),
                  verified: None, failed: false, ended: false }, sender)
    }

    #[test]
    fn both_live_target_and_receipt_are_required() {
        let before = Some((148, false));
        let after = Some((136, false));
        let (mut client, sender) = pending();
        sender.send(true).unwrap();
        assert!(!client.poll(before, Some(5)));
        assert!(client.verified.is_none());
        assert!(client.poll(after, Some(5)));
        assert!(client.verified.is_some());
        assert!(client.poll(before, Some(5)));
        assert!(!client.poll(after, Some(5)));
        assert!(client.verified.is_none());
        assert!(client.poll(None, None));
        assert!(client.ended && !client.failed);

        let (mut client, _sender) = pending();
        assert!(!client.poll(after, Some(5)));
        assert!(client.verified.is_none());
        client.pending.as_mut().unwrap().start = Instant::now() - LIMIT;
        assert!(client.poll(after, Some(5)));
        assert!(client.failed && client.verified.is_none());
    }

    #[test]
    fn pending_disconnect_or_replacement_is_an_unknown_outcome() {
        for (live, generation) in [(None, None), (Some((136, false)), Some(6))] {
            let (mut client, sender) = pending();
            sender.send(true).unwrap();
            assert!(client.poll(live, generation));
            assert!(client.failed && !client.ended && client.verified.is_none());
            assert!(!client.poll(Some((136, false)), Some(5)));
        }
    }

    #[cfg(target_os = "linux")]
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
            assert_eq!(read_receipt(client, message, Instant::now(), LIMIT).unwrap(), reply == good);
        }
        let (client, mut server) = UnixStream::pair().unwrap();
        server.write_all(good.as_bytes()).unwrap();
        assert!(read_receipt(client, message, Instant::now(), Duration::from_millis(50)).is_err());
    }
}
