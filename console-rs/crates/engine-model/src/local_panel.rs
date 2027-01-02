//! The local engine speaks the same tree protocol as the ordinary mixer.
//! Only explicit, observed actions may cross this connection. The generic
//! writer and optimistic controls stay closed in either layout.

use super::{Action, ControlId, EngineMixer, PanelControl, Store};

pub(super) struct Controls {
    #[cfg(all(feature = "local-socket", target_os = "linux"))]
    pending: Option<ua_engine::PendingPanelMute>,
    notice: Option<&'static str>,
    tree: u64,
}

impl Controls {
    pub(super) fn from_store(_store: &Store) -> Option<Self> {
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        if _store.connection()?.options().local_socket.is_some() {
            return Some(Self { pending: None, notice: None, tree: _store.tree_revision() });
        }
        None
    }

    pub(super) fn poll(&mut self, tree: u64) -> bool {
        if self.tree != tree {
            self.tree = tree;
            self.notice = None;
            #[cfg(all(feature = "local-socket", target_os = "linux"))]
            { self.pending = None; }
            return true;
        }
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        if let Some(result) = self.pending.as_ref().and_then(|p| p.try_take()) {
            use ua_engine::PanelMuteReceipt::*;
            self.pending = None;
            self.notice = match result {
                Confirmed => None,
                Declined => Some("Mute declined"),
                Unknown => Some("Mute unconfirmed"),
            };
            return true;
        }
        false
    }
}

impl EngineMixer {
    #[cfg(all(feature = "local-socket", target_os = "linux"))]
    pub fn connect_local(path: std::path::PathBuf, writes: bool) -> Self {
        let options = ua_engine::Options {
            local_socket: Some(path),
            allow_panel_mute: writes,
            send_identity: false,
            ..Default::default()
        };
        // The socket path replaces the TCP endpoint, even during reconnect.
        Self::connect_with(ua_engine::Endpoint::new("127.0.0.1", 0), options, false)
    }

    pub fn local_panel_status(&self) -> Option<&'static str> {
        let peer = self.local_panel.as_ref()?;
        match self.local_control(PanelControl::Mute) {
            Some(_) => Some("MON mute only"),
            None => peer.notice,
        }
    }

    #[cfg(all(feature = "local-socket", target_os = "linux"))]
    fn mute_binding(&self) -> Option<(ControlId, ua_engine::PanelMuteOffer)> {
        let peer = self.local_panel.as_ref()?;
        if !self.panel_live() || peer.pending.is_some() { return None; }
        let offer = self.store.panel_mute_offer()?;
        let strip = format!("surface/0/peer/{}/{}/{}/{}/{}/{}",
            offer.connection_id(), offer.generation(), offer.tree_revision(),
            offer.revision(), offer.nonce(), offer.property());
        Some((ControlId { strip: strip.into(), control: rack::Control::MonitorMute }, offer))
    }

    pub(super) fn local_control(&self, _kind: PanelControl) -> Option<ControlId> {
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        if _kind == PanelControl::Mute { return self.mute_binding().map(|(id, _)| id); }
        None
    }

    pub(super) fn apply_local(&mut self, _action: &Action) {
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        if let Action::Tap(id) | Action::Toggle(id) = _action
            && id.control == rack::Control::MonitorMute
        {
            let gesture = ua_engine::PanelGesture::begin();
            self.pump();
            let Some((current, offer)) = self.mute_binding() else { return };
            if &current != id { return; }
            if let Some(peer) = &mut self.local_panel {
                match self.store.request_panel_mute(&offer, gesture) {
                    Ok(request) => {
                        peer.pending = Some(request);
                        peer.notice = Some("Muting MON…");
                    }
                    Err(_) => peer.notice = Some("Mute unavailable"),
                }
            }
        }
    }
}
