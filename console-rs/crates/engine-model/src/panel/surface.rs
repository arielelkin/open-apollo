//! An opt-in presentation of one device in the existing mixer. Cache the
//! physical paths only. Values, meter samples and write gates stay in Store.

use super::{EngineMixer, InputStrip, MeterPaths, MeterReading, PanelControl, PanelOutput, PanelSurface,
            ReportedOutput, Value, monitor, source_label};
use rack::{Control, ControlId};
use ua_engine::{ConnectionState, InputKind, InsertPaths, PreampPaths, Status};

/// One advertised engine slot. No helper guesses, padded slots or optimistic
/// defaults from the artwork browser. All values describe the current tree.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SurfaceInsert<'a> {
    pub slot: &'a InsertPaths,
    pub leader: usize,
    pub active: Option<bool>,
    pub hosting: Option<bool>,
    /// Recording policy (true MON, false REC), independent of the actual tap.
    pub record_pre_effects: Option<bool>,
    /// An empty string is an explicitly empty slot. None is unknown.
    pub name: Option<&'a str>,
    pub status: Option<&'a str>,
    pub loading: bool,
    pub power: Option<bool>,
    pub latency: Option<u32>,
    /// Live native publication identity only. Neither a DSP activity signal
    /// nor a meter capability. Bind to the tree, full path and name as well.
    pub instance: Option<u64>,
}

#[derive(Clone, Copy, Default, PartialEq, Eq)]
pub(super) enum Source {
    #[default]
    None,
    Observer,
    Engine(usize),
}

impl EngineMixer {
    /// Select by engine device index, independent of cascade order. May be
    /// called before the first tree arrives. Never changes the connection,
    /// mixer topology, chosen owner, writer gates or observer restrictions.
    pub fn select_panel_device(&mut self, device: usize) {
        if self.panel_only || (self.panel_locked() && !(device == 0 && self.local_panel.is_some())) { return; }
        if self.panel_device != Some(device) { self.reset_surface_edits(); }
        self.panel_device = Some(device);
        self.refresh_panel_surface();
    }

    pub(crate) fn refresh_panel_surface(&mut self) {
        let store = &self.store;
        // A single-device observer always serves index 0. Keep its global
        // write lock even if this view requested a different unit.
        let source = if store.tree().is_panel(0) && self.panel_device.is_none_or(|d| d == 0) {
            Source::Observer
        } else if let Some(device) = self.panel_device
            && !self.panel_only && !self.panel_locked() && !store.tree().panel_restricted(device)
        {
            Source::Engine(device)
        } else {
            Source::None
        };
        let revisions = (store.tree_revision(), store.topology_revision(), store.node_revision());
        if self.panel_surface.revisions == revisions && self.panel_surface.source == source { return; }
        let mut surface = PanelSurface { source, revisions, ..PanelSurface::default() };
        match source {
            Source::Observer => surface.observe(store),
            Source::Engine(device) => surface.populate_engine(self, device),
            Source::None => (),
        }
        self.panel_surface = surface;
    }

    /// The unit used for this frame. A missing unit does not fall back to
    /// another device even when the remaining unit has the same model.
    pub fn surface_device(&self) -> Option<usize> {
        let store = &self.store;
        if self.panel_surface.revisions != (store.tree_revision(), store.topology_revision(), store.node_revision()) {
            return None;
        }
        let device = match self.panel_surface.source {
            Source::Observer if store.tree().is_panel(0) => 0,
            Source::Engine(device) if !self.panel_locked() && !store.tree().panel_restricted(device) => device,
            _ => return None,
        };
        store.topology_for_device(device).map(|t| t.device)
    }

    /// Display readiness does not confer any edit authority.
    pub fn surface_live(&self) -> bool {
        if self.panel_surface.source == Source::Observer { return self.panel_live(); }
        self.store.status() == &Status::Live && self.surface_device()
            .and_then(|d| self.store.topology_for_device(d)).is_some_and(|t| t.device_online)
    }

    /// Snapshots can display saved values. They have no live meter or owner.
    pub fn surface_ready(&self) -> bool {
        self.surface_live() || (matches!(self.panel_surface.source, Source::Engine(_))
            && self.store.is_snapshot() && self.surface_device().is_some())
    }

    fn surface_path(&self, path: &str) -> bool {
        self.surface_device().is_some_and(|d| path.starts_with(&format!("/devices/{d}/")))
    }

    /// Layout membership, including temporarily null values. Only the
    /// observer supplies physical direct-send state.
    pub fn surface_has(&self, path: &str) -> bool {
        if self.panel_surface.source == Source::Observer { return self.panel_reports(path); }
        !path.ends_with("/DirectMonitor") && self.surface_path(path) && self.store.tree().has_property(path)
    }

    pub fn surface_value(&self, path: &str) -> Option<&Value> {
        if self.panel_surface.source == Source::Observer { return self.panel_value(path); }
        if !self.surface_ready() || !self.surface_has(path) { return None; }
        self.store.value(path).filter(|v| !matches!(v, Value::Null))
    }

    pub fn surface_flag(&self, path: &str) -> Option<bool> {
        let Value::Bool(v) = self.surface_value(path)? else { return None };
        Some(*v)
    }

    pub fn surface_number(&self, path: &str) -> Option<f64> {
        let Value::Number(v) = self.surface_value(path)? else { return None };
        v.is_finite().then_some(*v)
    }

    /// Custom gain readout for one physical input on an ordinary panel.
    pub fn surface_gain_custom_text(&self, index: usize) -> Option<&str> {
        let Source::Engine(_) = self.panel_surface.source else { return None };
        let input = self.panel_surface.inputs.iter().find(|input| input.index == index)?;
        let value = self.surface_value(&input.preamp.as_ref()?.custom_display_text())?.as_str()?;
        crate::custom_gain_text(value)
    }

    pub fn surface_source(&self, strip: &InputStrip) -> Option<String> {
        if self.panel_surface.source == Source::Observer { return self.panel_source(strip); }
        if let Some(p) = strip.preamp.as_ref().filter(|p| p.has_hi_z)
            && self.surface_flag(&p.hi_z())?
        { return Some("HI-Z".into()); }
        let io = self.surface_value(&strip.io_type_path())?.as_str()?.trim();
        (!io.is_empty()).then(|| source_label(io))
    }

    /// Physical input index, including the right leg of a linked strip.
    /// Resolve against this frame's mixer topology before reading any slots.
    pub fn surface_inserts(&self, index: usize) -> Vec<SurfaceInsert<'_>> {
        let Source::Engine(device) = self.panel_surface.source else { return vec![] };
        if !self.surface_ready() { return vec![]; }
        let Some(input) = self.physical_preamps(device).find(|p| p.index == index) else { return vec![] };
        let strip = input.strip;
        let online = format!("/devices/{device}/DeviceOnline");
        let active = self.surface_flag(&strip.active());
        let record_pre_effects = self.surface_flag(&strip.record_pre_effects());
        let hosting = match self.store.value("/NativePluginHosting") {
            Some(Value::Bool(v)) => Some(*v),
            _ => None,
        };
        let live = hosting == Some(true) && active == Some(true) && strip.enabled_by_user
            && self.surface_live() && self.surface_flag(&online) == Some(true)
            && self.store.connection().is_some_and(|c| c.status() == ConnectionState::Ready);

        // A reconnected device, a relink or a re-enabled host can leave
        // previous handles in the tree until the next publication.
        let binding_revision = ["/NativePluginHosting", &online, &strip.active(), &strip.stereo()]
            .into_iter().map(|p| self.store.path_revision(p)).max().unwrap_or(0);
        strip.inserts.iter().map(|slot| {
            let name = self.str_at(&slot.effect_name()).filter(|s| s.is_empty() || !s.trim().is_empty());
            let status = self.str_at(&slot.status());
            let loading = self.slot_loading(slot)
                || status.is_some_and(|s| s == "Loading" || s.starts_with("Preparing"));
            let power = self.surface_flag(&slot.power());
            let latency = self.surface_number(&slot.latency())
                .filter(|n| n.fract() == 0.0 && (0.0..=u32::MAX as f64).contains(n))
                .map(|n| n as u32);
            let instance = (|| {
                if !live || loading || name?.is_empty() || !status?.is_empty() { return None; }
                power?;
                latency?;
                // Rack indexes the vector by position. Sparse slots may be
                // readable here without having a matching rack control.
                let k = u8::try_from(slot.index).ok()?;
                let id = ControlId { strip: strip.base.as_str().into(), control: Control::Insert(k) };
                if self.insert_slot(&id).as_ref() != Some(slot) { return None; }
                // The daemon publishes the handle last. Reject the old one
                // between a name/status push and the new instance, including
                // same-name reloads. Initial tree values all have revision 0.
                let path = slot.effect_instance();
                let revision = self.store.path_revision(&path);
                if binding_revision > revision
                    || self.store.path_revision(&slot.effect_name()) > revision
                    || self.store.path_revision(&slot.status()) > revision
                { return None; }
                // Store represents pointer properties as f64.
                let n = self.surface_number(&path)?;
                (n.fract() == 0.0 && (1.0..9_007_199_254_740_992.0).contains(&n)).then_some(n as u64)
            })();
            SurfaceInsert {
                slot, leader: strip.index, active, hosting, record_pre_effects,
                name, status, loading, power, latency, instance,
            }
        }).collect()
    }

    pub fn surface_meter(&self, path: &MeterPaths) -> MeterReading {
        self.surface_meter_sample(path).unwrap_or_default()
    }

    /// A live null level withdraws the reading. Stock meters keep
    /// their normal idle display when the device or metering is offline.
    pub fn surface_meter_sample(&self, path: &MeterPaths) -> Option<MeterReading> {
        if self.panel_surface.source == Source::Observer { return self.panel_meter_if_available(path); }
        if !self.live_meters || !self.surface_live() || !self.surface_path(&path.base) {
            return Some(MeterReading::SILENT);
        }
        // Stock streams send deltas, so even silence can be current indefinitely.
        // Only a subscribed pulse can establish (or withdraw) freshness.
        if self.store.subscribed_paths().contains("/MeterPulse/value")
            && (self.meters_asleep || !self.store.meters().last_panel_progress()
                .is_some_and(|t| t.elapsed() < crate::PANEL_TIMEOUT))
        {
            return None;
        }
        if !path.level_advertised(self.store.tree()) { return None; }
        self.store.meters().reading_if_available(&path.base)
    }

    /// The cue selected on a headphone output is independent of its level.
    pub fn surface_headphone_mix(&self, output: &PanelOutput) -> Option<String> {
        if !matches!(output.knob, Some(PanelControl::Headphones(_))) { return None; }
        let path = format!("{}/MixInSource", output.report.base);
        let source = self.surface_value(&path)?.as_str()?.trim();
        (!source.is_empty()).then(|| crate::surfaces::hp_label(source))
    }

    /// A headphone level, when supplied, is tapered on an ordinary engine.
    /// MixInSource only selects a bus and can never supply a level.
    pub fn surface_output_db(&self, output: &PanelOutput) -> Option<f64> {
        let path = output.report.level.as_deref()?;
        let value = self.surface_number(path)?;
        if path.ends_with("/CRMonitorLevelTapered") {
            let model = self.str_at(&format!("/devices/{}/DeviceTypeID", self.surface_device()?))?;
            let taper = monitor::for_model(model)?;
            (0.0..=1.0).contains(&value).then(|| taper.db_from_tapered(value))
        } else {
            Some(value)
        }
    }

    pub fn surface_alt_selection(&self) -> Option<u8> {
        if self.panel_surface.source == Source::Observer { return self.panel_alt_selection(); }
        let n = self.surface_number(&format!("/devices/{}/AltMonSelection", self.surface_device()?))?;
        (n.fract() == 0.0 && (0.0..=255.0).contains(&n)).then_some(n as u8)
    }

    pub fn surface_selection(&self) -> Option<&str> {
        if self.panel_surface.source == Source::Observer { return self.panel_selection(); }
        let panel = self.panel_surface();
        let unit = self.store.topology_for_device(self.surface_device()?)?;
        let mut direct = panel.inputs.iter().map(|s| s.base.as_str())
            .chain(panel.outputs.iter().map(|o| o.report.base.as_str()))
            .filter(|base| self.surface_flag(&format!("{base}/SelectedOnFront")) == Some(true));
        let mut focus = direct.next();
        if direct.next().is_some() { return None; }

        // The daemon may report headphone focus on a CUE flag. Resolve
        // only aliases supplied by that device, never from a cue's mix.
        for cue in &unit.cues {
            let flag = cue.selected_on_front();
            if self.surface_flag(&flag) != Some(true) { continue; }
            let Some(alias) = self.store.property(&flag)?.extra.get("headphone_output") else { continue };
            let index = usize::try_from(alias.as_u64()?).ok()?;
            let hp = unit.headphones.iter().find(|hp| hp.index == index)?;
            let base = hp.base.as_str();
            if focus.is_some_and(|path| path != base)
                || (focus.is_none() && self.surface_has(&format!("{base}/SelectedOnFront")))
            { return None; }
            focus = Some(base);
        }
        focus
    }
}

impl PanelSurface {
    fn populate_engine(&mut self, mixer: &EngineMixer, device: usize) {
        let store = &mixer.store;
        let Some(t) = store.topology_for_device(device) else { return };
        let tree = store.tree();
        self.name = t.device_name.clone();
        self.alt = tree.has_property(&format!("/devices/{device}/AltMonSelection"));
        // These are physical display rows. Mixer sends and inserts belong
        // to the actual (possibly linked) strip returned by physical_preamps.
        for input in mixer.physical_preamps(device) {
            let strip = input.strip;
            let lane = usize::from(input.index != strip.index);
            let base = input.base;
            self.inputs.push(InputStrip {
                device, index: input.index, right_index: None,
                name: input.name.map(str::to_owned).unwrap_or_else(|| format!("IN {}", input.index.saturating_add(1))),
                default_name: None, kind: InputKind::Analog,
                io_type: mixer.str_at(&format!("{base}/IOType")).map(str::to_owned),
                io_type_choices: if lane == 0 { strip.io_type_choices.clone() } else { vec![] },
                io_type_selectable: lane == 0 && strip.io_type_selectable, stereo_linkable: false,
                is_active: strip.is_active, is_hidden: strip.is_hidden, enabled_by_user: strip.enabled_by_user,
                preamp: PreampPaths::for_input(tree, &base),
                meters: strip.meters.get(lane).cloned().into_iter().collect(),
                sends: vec![], inserts: vec![], preamp_meter: None, base,
            });
        }
        let mut add = |base: &str, name: &str, meters: &[MeterPaths], level: Option<String>, knob| {
            let field = |key| {
                let path = format!("{base}/{key}");
                tree.has_property(&path).then_some(path)
            };
            let report = ReportedOutput {
                base: base.into(), name: name.into(),
                io_type: mixer.str_at(&format!("{base}/IOType")).map(str::to_owned),
                meters: meters.to_vec(), level,
                mute: field("Mute"), dim: field("DimOn"), mono: field("MixToMono"),
            };
            self.outputs.push(PanelOutput { report, knob: Some(knob) });
        };
        if let Some(mon) = &t.monitor {
            let db = mon.level_db();
            let level = if tree.has_property(&db) { db } else { mon.level() };
            add(&mon.base, &mon.name, &mon.meters, Some(level), PanelControl::Level);
        }
        for hp in &t.headphones {
            add(&hp.base, &hp.name, &hp.meters, hp.level.clone(), PanelControl::Headphones(hp.number));
        }
        self.headphones = t.headphones.len();
    }
}
