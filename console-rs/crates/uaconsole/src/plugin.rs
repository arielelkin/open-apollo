//! Plug-in windows from the plugin-ui crate as overlay panels.
//!
//! Tapping a loaded insert (or Unison) slot opens UAD Console's plug-in window
//! ([`plugin_ui::PluginWindow`]): the title bar, the UAPW toolbar and the plug-in's panel (its
//! ConsoleLink spec, else the generic parameter list). With an engine model the panel reads and
//! writes the slot's `parameters/<k>` through the engine store (writes obey the store's gate,
//! read-only by default); with preview data it edits local values.
//!
//! UA's HTML GUIs (lunacomponents) need the `webview` feature. With it, a plug-in that has one
//! opens UA's GUI in a WebKitGTK top-level window next to our chrome, served by a per-window
//! UANet bridge on 127.0.0.1 that answers from the engine slot (WEBBRIDGE.md). wgpu and GTK
//! surfaces cannot share one window portably, and Wayland clients cannot position their own
//! top-level windows, so the GUI window is placed by the compositor; the chrome's editor area
//! says where the GUI is. Without the feature, those plug-ins show their spec panel.

use std::cell::RefCell;
use std::rc::Rc;
use std::sync::Arc;

use engine_model::EngineMixer;
use houston::{ImageCache, Rect};
use plugin_ui::{
    Content, EngineSlot, LunaLibrary, MeterPoller, MockParams, ParamSnapshot, ParamSource, PluginScales,
    PluginSpecLibrary, PluginWindow, WindowEvent,
};
use rack::model::{InsertState, StripInfo};
use rack::presets::{PresetCmd, PresetScope};
use rack::{Action, Control, ControlId, Hit, Interaction, MixerModel, PluginWindowButton as B, Ui};
use ua_engine::InsertPaths;
use winit::keyboard::NamedKey;

use crate::overlay::{Panel, PanelResponse, PluginHook, PointerEvent, UNISON_SLOT};
use crate::panel::inserts;

#[derive(Default)]
pub struct PluginUiHook {
    specs: Option<Arc<PluginSpecLibrary>>,
    luna: Arc<LunaLibrary>,
    /// Host UA's HTML GUIs when one matches (needs the webview; off until the app embeds it).
    pub prefer_web: bool,
    /// Resize Plug-In scales, per plug-in and Apply To All (persisted).
    scales: Rc<RefCell<PluginScales>>,
}

/// The plug-in window's Documentation link (Help & Video). Console links each plug-in's own
/// manual; the bundles do not carry that address, so this is UA's Apollo / UAD-2 documentation
/// section (a Rack.dll string).
const PLUGIN_DOCS_URL: &str = "https://help.uaudio.com/hc/en-us/sections/12262368930324-Apollo-UAD-2-Documentation";

fn open_url(url: &str) {
    let opener = if cfg!(target_os = "macos") { "open" } else { "xdg-open" };
    if let Err(e) = std::process::Command::new(opener).arg(url).spawn() {
        log_line(&format!("{opener} {url}: {e}"));
    }
}

impl PluginUiHook {
    /// Finds the spec folder (and registers it with `images`, which gfx draws through) and the
    /// lunacomponents.
    pub fn new(images: &ImageCache) -> Self {
        let specs = PluginSpecLibrary::locate().map(Arc::new);
        match &specs {
            Some(lib) => {
                lib.attach(images);
                log_line(&format!("plug-in specs: {} in {}", lib.entries.len(), lib.folder.display()));
            }
            None => log_line("plug-in specs: none found (generic parameter lists only)"),
        }
        Self {
            specs,
            luna: Arc::new(LunaLibrary::locate()),
            prefer_web: cfg!(feature = "webview"),
            scales: Rc::new(RefCell::new(PluginScales::load())),
        }
    }
}

fn log_line(s: &str) {
    eprintln!("uaconsole: {s}");
}

fn engine(model: &dyn MixerModel) -> Option<&EngineMixer> {
    model.as_any()?.downcast_ref()
}

fn engine_mut(model: &mut dyn MixerModel) -> Option<&mut EngineMixer> {
    model.as_any_mut()?.downcast_mut()
}

/// A strip by id; `inN` / `auxN` (the preview's ids) also name the model's Nth input / aux.
fn resolve_strip(model: &dyn MixerModel, id: &str) -> Option<StripInfo> {
    let inputs = model.inputs();
    let auxes = model.auxes();
    if let Some(s) = inputs.iter().chain(&auxes).find(|s| &*s.id == id) {
        return Some(s.clone());
    }
    let nth = |list: &[StripInfo], rest: &str| rest.parse::<usize>().ok().and_then(|n| list.get(n).cloned());
    match (id.strip_prefix("aux"), id.strip_prefix("in")) {
        (Some(n), _) => nth(&auxes, n),
        (_, Some(n)) => nth(&inputs, n),
        _ => None,
    }
}

impl PluginHook for PluginUiHook {
    fn on_open_plugin(&mut self, strip_id: &str, slot: u8, model: &dyn MixerModel) -> Option<Box<dyn Panel>> {
        if let Some(mixer) = crate::panel::observer(model) {
            let fx = inserts::inspected(mixer, strip_id, slot)?;
            let name = fx.name?;
            let title = format!("Input {}  ·  Insert {}  ·  {name}", fx.leader.saturating_add(1), fx.slot.index + 1);
            let window = PluginWindow::open(fx.slot.base.as_str(), name, &title, None, None, false);
            return Some(self.editor(model, strip_id.into(), slot, window, Some(fx.slot.clone())));
        }
        let strip = resolve_strip(model, strip_id)?;
        let state = if slot == UNISON_SLOT {
            model.unison(&strip)
        } else {
            model.inserts(&strip).get(slot as usize).cloned()?
        };
        // An empty slot opens Console's plug-in browser, not a window.
        let InsertState::Loaded { name, power } = state else { return None };
        let channel = model.main(&strip).name;
        let channel = if channel.is_empty() { strip.title.clone() } else { channel };
        let which = if slot == UNISON_SLOT { "Unison".to_string() } else { format!("Insert {}", slot as u32 + 1) };
        let paths = engine(model)
            .and_then(|e| e.insert_slot(&ControlId { strip: strip.id.clone(), control: Control::Insert(slot) }));
        let slot_path =
            paths.as_ref().map(|p| p.base.clone()).unwrap_or_else(|| format!("{}/effects/{slot}", strip.id));
        let mut window = PluginWindow::open(
            slot_path,
            &name,
            &format!("{channel}, {which}"),
            self.specs.as_deref(),
            Some(&self.luna),
            self.prefer_web,
        );
        window.chrome.power = power;
        // Spec panels with mono/stereo variants (state `channels`, `monoSize`).
        window.set_channel_layout(strip.stereo);
        window.scale = self.scales.borrow().get(&name);
        window.version = self.luna.component_for_effect(&name).and_then(|c| c.version.clone());
        window.insert_menu = Some(rack::menu::plugin_insert_menu(model, &strip.id, slot));
        match &window.availability {
            Some(plugin_ui::Availability::Pending(ids)) => log_line(&format!(
                "{name}: panel art not generated yet ({} ids, e.g. {}); run `oa-assets build` and reopen",
                ids.len(),
                ids[0]
            )),
            Some(plugin_ui::Availability::Unavailable(ids)) => log_line(&format!(
                "{name}: no panel from this install ({} ids without a recipe, e.g. {}); showing the parameter list",
                ids.len(),
                ids[0]
            )),
            _ => {}
        }
        if !self.prefer_web {
            if let Some(gui) = self.luna.component_for_effect(&name) {
                log_line(&format!(
                    "{name}: UA's web GUI ({}) is available; showing the {} panel",
                    gui.id,
                    window.content.kind()
                ));
            }
        }
        Some(self.editor(model, strip.id, slot, window, paths))
    }
}

impl PluginUiHook {
    fn editor(&self, model: &dyn MixerModel, strip: Arc<str>, slot: u8,
              mut window: PluginWindow, paths: Option<InsertPaths>) -> Box<dyn Panel> {
        let offline = match (&paths, &window.content) {
            (Some(_), _) => None,
            (None, Content::Spec(p)) => Some(MockParams::from_spec(&p.spec)),
            (None, _) => Some(MockParams::default()),
        };
        let snapshot = match (&offline, engine(model), &paths) {
            (Some(m), ..) => ParamSnapshot::capture(m),
            (None, Some(e), Some(p)) => ParamSnapshot::capture(&EngineSlot::peek(e.store(), p.clone()).view(e.store())),
            _ => ParamSnapshot::default(),
        };
        window.inline_popover = false;
        Box::new(WindowPanel {
            surface_editable: crate::panel::observer(model).map(|_| false),
            popup: None,
            strip,
            slot,
            mixer_actions: Vec::new(),
            window,
            pending: paths,
            engine: None,
            offline,
            snapshot,
            hits: Vec::new(),
            interaction: Interaction::default(),
            row_focus: None,
            viewport: None,
            panel_gesture: false,
            meter_poll: MeterPoller::new(),
            origin: (0.0, 0.0),
            title_bar: Rect::default(),
            specs: self.specs.clone(),
            scales: self.scales.clone(),
            plugin_path: None,
            #[cfg(feature = "webview")]
            web: None,
        })
    }
}

/// One open plug-in window.
pub struct WindowPanel {
    /// Some only for the built-in layout. There the strip key binds a
    /// particular publication, never an assignment or a toolbar command.
    surface_editable: Option<bool>,
    /// The mixer strip and slot it shows (its ⋮ menu acts on them).
    strip: Arc<str>,
    slot: u8,
    /// Rows of the ⋮ menu picked since the shell last asked (mixer controls).
    mixer_actions: Vec<Action>,
    /// The open menu's extent in window points.
    popup: Option<Rect>,
    window: PluginWindow,
    /// The engine slot, opened (refresh + subscriptions) on the first sync.
    pending: Option<InsertPaths>,
    engine: Option<EngineSlot>,
    /// Local values when there is no engine (preview data).
    offline: Option<MockParams>,
    /// What the last sync read, for drawing.
    snapshot: ParamSnapshot,
    hits: Vec<Hit>,
    interaction: Interaction,
    /// Parameter ordinal, independent of scrolling and the number of segments in a row.
    row_focus: Option<u16>,
    viewport: Option<Rect>,
    /// A press went to the spec panel's own gestures (its moves and release follow it).
    panel_gesture: bool,
    /// The spec panel's meters (read-only VendorSpecific gets while the window is open).
    meter_poll: MeterPoller,
    origin: (f32, f32),
    /// Its title bar at the last build (window points).
    title_bar: Rect,
    #[cfg_attr(not(feature = "webview"), allow(dead_code))]
    specs: Option<Arc<PluginSpecLibrary>>,
    scales: Rc<RefCell<PluginScales>>,
    /// The plug-in's catalogue entry (`/plugins/N`), for the footer's START DEMO.
    plugin_path: Option<String>,
    /// UA's HTML GUI, its window and bridge (web content only).
    #[cfg(feature = "webview")]
    web: Option<web::WebHost>,
}

impl WindowPanel {
    fn refresh(&mut self, model: &mut dyn MixerModel) {
        if self.surface_editable.is_none() {
            self.window.insert_menu = Some(rack::menu::plugin_insert_menu(&*model, &self.strip, self.slot));
            if let Some(s) = resolve_strip(&*model, &self.strip) {
                self.window.preset_tree = model.plugin_presets(&s, self.slot);
                self.window.presets = rack::presets::flatten(&self.window.preset_tree);
                self.window.paste_enabled = model.can_paste_plugin_settings(&s, self.slot);
            }
            let footer = model.plugin_footer(&self.window.effect_name);
            self.window.chrome.status = footer.as_ref().map(|f| f.status.clone());
            self.window.chrome.status_state = footer.as_ref().map(|f| f.state).unwrap_or(0);
            self.window.chrome.action = footer.as_ref().and_then(|f| f.action.clone());
            self.plugin_path = footer.and_then(|f| f.plugin_path);
        }
        if let Some(e) = engine_mut(model) {
            let store = e.store_mut();
            if self.engine.is_none() {
                if let Some(paths) = self.pending.take() {
                    self.engine = Some(EngineSlot::open(store, paths));
                }
            }
            if let Some(slot) = &mut self.engine {
                let changed = slot.sync(store);
                if let Some(editable) = &mut self.surface_editable {
                    *editable = slot.can_edit(store);
                    if changed || !*editable || slot.loading() {
                        self.interaction.pointer_up();
                        self.row_focus = None;
                    }
                }
                self.window.loading = slot.loading();
                self.window.loading_text = slot.loading_text(store).unwrap_or_default();
                self.snapshot = ParamSnapshot::capture(&slot.view(store));
                if self.row_focus.is_some_and(|k| !self.snapshot.writable(k)) {
                    self.row_focus = None;
                }
                if let Some(p) = slot.power(store) {
                    self.window.chrome.power = p;
                }
                self.window.chrome.preset = slot.preset(store).unwrap_or_else(|| "Default".into());
            }
        } else if let Some(m) = &self.offline {
            self.snapshot = ParamSnapshot::capture(m);
        }
        #[cfg(feature = "webview")]
        self.serve_web(model);
    }

    /// Opens UA's GUI on first use, then services GTK and the bridge (called at the meter rate: the
    /// panel is live while a GUI is open).
    #[cfg(feature = "webview")]
    fn serve_web(&mut self, model: &mut dyn MixerModel) {
        let Content::Web(component) = &self.window.content else { return };
        if self.web.is_none() {
            match web::WebHost::open(component, &self.window, &self.snapshot, self.specs.as_deref()) {
                Ok(host) => self.web = Some(host),
                Err(e) => {
                    log_line(&format!("{}: web GUI: {e}", self.window.effect_name));
                    return;
                }
            }
        }
        let Some(host) = &mut self.web else { return };
        match (&self.engine, engine_mut(model)) {
            (Some(slot), Some(e)) => {
                let writes = e.store().writer().writes_enabled;
                host.service(&mut slot.view_mut(e.store_mut()), writes);
            }
            _ => match &mut self.offline {
                Some(m) => host.service(m, true),
                None => host.service(&mut self.snapshot, false),
            },
        }
    }

    fn apply(&mut self, action: &Action, model: &mut dyn MixerModel) -> Option<WindowEvent> {
        self.with_params(model, |window, params| window.apply(action, params))
    }

    /// Runs `f` on the window with the slot's live parameters (engine, offline values, or the
    /// last snapshot).
    fn with_params<R>(
        &mut self,
        model: &mut dyn MixerModel,
        f: impl FnOnce(&mut PluginWindow, &mut dyn ParamSource) -> R,
    ) -> R {
        if let (Some(slot), Some(e)) = (&self.engine, engine_mut(model)) {
            let mut params = slot.view_mut(e.store_mut());
            return f(&mut self.window, &mut params);
        }
        match &mut self.offline {
            Some(m) => f(&mut self.window, m),
            None => f(&mut self.window, &mut self.snapshot),
        }
    }

    fn button(&mut self, b: B, model: &mut dyn MixerModel) {
        match b {
            B::Power => {
                let on = !self.window.chrome.power;
                match (&self.engine, engine_mut(model)) {
                    (Some(slot), Some(e)) => slot.set_power(e.store_mut(), on),
                    _ => self.window.chrome.power = on,
                }
            }
            B::PresetItem(i) => {
                if let Some(v) = self.window.presets.get(i as usize).cloned() {
                    self.load_preset(&v, model);
                }
            }
            B::PresetPrev | B::PresetNext => {
                let delta = if b == B::PresetNext { 1 } else { -1 };
                if let Some(v) = rack::presets::step(&self.window.presets, &self.window.chrome.preset, delta) {
                    self.load_preset(&v, model);
                }
            }
            B::PresetSave => model.apply(&Action::Tap(self.preset_id(PresetCmd::Save))),
            // Preset Browser...: the mixer's PRESETS tab on this insert (SAVE AS, RENAME, …).
            B::PresetBrowser => self.mixer_actions.push(Action::Tap(ControlId {
                strip: self.strip.clone(),
                control: Control::Menu(rack::menu::MenuCmd::Presets(PresetScope::Insert(self.slot))),
            })),
            B::Copy => model.apply(&Action::Tap(self.preset_id(PresetCmd::CopySettings))),
            B::Paste => model.apply(&Action::Tap(self.preset_id(PresetCmd::PasteSettings))),
            B::Scale(pct) => {
                self.scales.borrow_mut().set(&self.window.effect_name, pct);
                self.window.scale = pct;
                self.rescale_web();
            }
            B::ApplyToAll => {
                self.scales.borrow_mut().apply_to_all(self.window.scale);
                self.window.popover = None;
            }
            // Help & Video › Documentation.
            B::Help => open_url(PLUGIN_DOCS_URL),
            // `Rack_PlugInFooter::DoStateClicked` → StartDemo; BUY opens UA's store.
            B::FooterState | B::FooterAction => {
                match (self.window.chrome.action.as_deref(), &self.plugin_path, engine_mut(model)) {
                    (Some("START DEMO"), Some(path), Some(e)) => e.start_plugin_demo(path),
                    (Some("BUY"), ..) => open_url("https://www.uaudio.com/"),
                    _ => {}
                }
            }
            other => log_line(&format!("plug-in window: {other:?} is not implemented yet")),
        }
    }

    fn preset_id(&self, cmd: PresetCmd) -> ControlId {
        ControlId { strip: self.strip.clone(), control: Control::PresetCmd(PresetScope::Insert(self.slot), cmd) }
    }

    /// Loads `[folder/]name` into the slot (`set <effect>/Preset/value`, one undo step).
    fn load_preset(&mut self, value: &str, model: &mut dyn MixerModel) {
        model.set_text(
            &ControlId { strip: self.strip.clone(), control: Control::Preset(PresetScope::Insert(self.slot)) },
            value,
        );
        self.window.chrome.preset = value.to_string();
    }

    /// UA's HTML GUI follows the window's scale.
    fn rescale_web(&mut self) {
        #[cfg(feature = "webview")]
        if let Some(host) = &mut self.web {
            host.set_scale(self.window.scale as f64 / 100.0);
        }
    }

    fn close(&mut self, model: &mut dyn MixerModel) {
        if let (Some(slot), Some(e)) = (&mut self.engine, engine_mut(model)) {
            slot.close(e.store_mut());
        }
        #[cfg(feature = "webview")]
        if let Some(host) = self.web.take() {
            host.close();
        }
    }
}

impl Panel for WindowPanel {
    fn matches_plugin(&self, strip_id: &str, slot: u8, model: &dyn MixerModel) -> bool {
        if self.surface_editable.is_some() {
            return self.slot == slot && &*self.strip == strip_id
                && engine(model).and_then(|m| inserts::inspected(m, strip_id, slot)).is_some();
        }
        let Some(strip) = resolve_strip(model, strip_id) else { return false };
        if self.slot != slot || strip.id != self.strip {
            return false;
        }
        let state = if slot == UNISON_SLOT { Some(model.unison(&strip)) } else { model.inserts(&strip).get(slot as usize).cloned() };
        // A replacement may reuse both the title and the instance handle. Let
        // the stack close the old editor and discard its in-progress gestures.
        matches!(state, Some(InsertState::Loaded { name, .. }) if name == self.window.effect_name)
            && self.engine.as_ref().is_none_or(|editor| engine(model).is_some_and(|m| editor.matches_load(m.store())))
    }

    fn plugin_slot(&self) -> Option<(String, u8)> {
        Some((self.strip.to_string(), self.slot))
    }

    fn closed(&mut self, model: &mut dyn MixerModel) {
        self.close(model);
    }

    fn fit_viewport(&mut self, area: Rect) {
        if self.surface_editable.is_some() {
            self.viewport = Some(area);
        }
    }

    fn size(&self) -> (f32, f32) {
        if self.surface_editable.is_some() {
            let (w, h) = self.window.editor_size(&self.snapshot);
            let h = h.min(14. * plugin_ui::generic::ROW_H + 8.) + inserts::PARAM_HEADER;
            return self.viewport.map_or((w, h), |area| (w.min(area.w), h.min(area.h)));
        }
        self.window.size(&self.snapshot)
    }

    fn build(&mut self, ui: &mut Ui, rect: Rect) {
        self.origin = (rect.x, rect.y);
        let first = ui.hits.len();
        if let Some(editable) = self.surface_editable {
            // The viewport can shrink around a focused row, or grow while scrolled to the end.
            let height = (rect.h - inserts::PARAM_HEADER).max(0.);
            if !inserts::fits_parameter_row(rect.w, rect.h) {
                self.row_focus = None;
            }
            if let Content::Generic(panel) = &mut self.window.content {
                let mut scroll = panel.scroll;
                if let Some(k) = self.row_focus
                    && let Some(i) = panel.rows(&self.snapshot).iter().position(|&id| id == k)
                {
                    let row = plugin_ui::GenericPanel::row_layout(rect.w, i).row;
                    scroll = scroll.clamp(row.max_y() - height, row.y);
                }
                panel.scroll_by(scroll - panel.scroll, height, &self.snapshot);
            }
            inserts::parameters(ui, rect, &self.window, &self.snapshot, editable);
            if let Some(k) = self.row_focus
                && let Some(hit) = ui.hits[first..].iter().find(|h| matches!(h.id.control,
                    Control::PluginParam(i) | Control::PluginStep(i, _) if i == k))
            {
                let row = Rect::new(rect.x, hit.rect.y - ui.abs(Rect::default()).y, rect.w - 6., hit.rect.h);
                let amber = houston::Rgba::rgb8(255, 202, 109);
                ui.fill(row, amber.with_alpha(0.14));
                ui.fill(Rect { w: 3., ..row }, amber);
            }
        } else {
            self.title_bar = self.window.build(ui, self.origin, &self.snapshot).title_bar;
        }
        // The stack drops panel hits from the frame; keep ours for `pointer`.
        self.hits = ui.hits[first..].to_vec();
    }

    fn build_popups(&mut self, ui: &mut Ui, _rect: Rect) {
        let first = ui.hits.len();
        self.window.build_popover(ui, self.origin, &self.snapshot);
        let new = &ui.hits[first..];
        self.popup = new.iter().map(|h| h.rect).reduce(|a, b| {
            let (x0, y0) = (a.x.min(b.x), a.y.min(b.y));
            Rect::new(x0, y0, a.max_x().max(b.max_x()) - x0, a.max_y().max(b.max_y()) - y0)
        });
        self.hits.extend_from_slice(new);
    }

    fn popup_rect(&self) -> Option<Rect> {
        self.popup
    }

    fn key(&self) -> Option<String> {
        if self.surface_editable.is_some() { return Some(self.window.slot.to_string()); }
        Some(format!("{}:{}", self.strip, self.slot))
    }

    fn title(&self) -> Option<String> {
        Some(self.window.chrome.title.clone())
    }

    fn title_bar_at(&self, x: f32, y: f32) -> bool {
        self.title_bar.contains(x, y) && !self.hits.iter().any(|h| h.rect.contains(x, y))
    }

    fn hits(&self) -> &[Hit] {
        &self.hits
    }

    fn key_press(&mut self, key: NamedKey, shift: bool, model: &mut dyn MixerModel) -> PanelResponse {
        use NamedKey::{ArrowDown, ArrowLeft, ArrowRight, ArrowUp, Tab};
        if !self.modal() || !matches!(key, Tab | ArrowUp | ArrowDown | ArrowLeft | ArrowRight) {
            return PanelResponse::Ignored;
        }
        model.pump();
        if !self.matches_plugin(&self.strip, self.slot, model) { return PanelResponse::Close; }
        let previous = std::mem::take(&mut self.snapshot);
        self.refresh(model);
        if self.surface_editable != Some(true) || self.window.loading { return PanelResponse::Handled; }

        let (width, height) = self.size();
        if !inserts::fits_parameter_row(width, height) {
            return PanelResponse::Handled;
        }
        if key == Tab {
            let Content::Generic(panel) = &self.window.content else { return PanelResponse::Ignored };
            // Traverse the whole list. Build reveals the row in the current viewport.
            let mut order = panel.rows(&self.snapshot);
            order.retain(|&k| self.snapshot.writable(k));
            if shift { order.reverse(); }
            self.row_focus = order.iter().position(|&k| Some(k) == self.row_focus)
                .and_then(|i| order.get(i + 1)).or(order.first()).copied();
            return PanelResponse::Handled;
        }

        let Some(k) = self.row_focus else { return PanelResponse::Handled };
        let p = &self.snapshot.params[&k];
        let Some(value) = p.pending.or(p.value) else { return PanelResponse::Handled };
        // A pending target may have become the readback since the last frame.
        if previous.params.get(&k).and_then(|old| old.pending.or(old.value)) != Some(value) {
            return PanelResponse::Handled;
        }
        let up = matches!(key, ArrowUp | ArrowRight);
        let n = p.steps.len();
        let id = |control| ControlId { strip: self.window.slot.clone(), control };
        if n > 1 {
            let at = plugin_ui::params::step_index(value, n);
            let next = if up { (at + 1).min(n - 1) } else { at.saturating_sub(1) };
            if next != at && let Ok(step) = u16::try_from(next) {
                self.apply(&Action::Tap(id(Control::PluginStep(k, step))), model);
            }
        } else {
            let delta = if shift { 0.001 } else { 0.01 };
            let next = (value + if up { delta } else { -delta }).clamp(0., 1.);
            if next != value {
                self.apply(&Action::Set(id(Control::PluginParam(k)), next), model);
            }
        }
        self.refresh(model);
        PanelResponse::Handled
    }

    fn pointer(&mut self, ev: PointerEvent, model: &mut dyn MixerModel) -> PanelResponse {
        let (dx, dy) = self.origin;
        if self.surface_editable.is_some() {
            model.pump();
            if !self.matches_plugin(&self.strip, self.slot, model) {
                self.close(model);
                return PanelResponse::Close;
            }
            if let PointerEvent::Wheel { lines, .. } = ev
                && (!lines.is_finite() || lines == 0.)
            {
                return PanelResponse::Ignored;
            }
            if matches!(ev, PointerEvent::Down { .. } | PointerEvent::Wheel { .. }) {
                self.row_focus = None;
            }
            let (x, y) = ev.pos();
            if !x.is_finite() || !y.is_finite() {
                self.interaction.pointer_up();
                return PanelResponse::Handled;
            }
            if let PointerEvent::Wheel { lines, .. } = ev {
                let height = (self.size().1 - inserts::PARAM_HEADER).max(0.);
                if let Content::Generic(panel) = &mut self.window.content && !self.interaction.is_dragging() {
                    panel.scroll_by(-lines * crate::app::SCROLL_PER_LINE, height, &self.snapshot);
                }
                return PanelResponse::Handled;
            }
            // Check the displayed target only. Meter updates and changes
            // to unrelated rows must neither steal Close nor block a knob.
            let editable = self.surface_editable;
            let previous = std::mem::take(&mut self.snapshot);
            self.refresh(model);
            if matches!(ev, PointerEvent::Down { .. })
                && let Some(hit) = self.hits.iter().rev().find(|h| h.rect.contains(x + dx, y + dy))
                && let Control::PluginParam(k) | Control::PluginStep(k, _) = hit.id.control
            {
                if editable != self.surface_editable || !previous.params.keys().eq(self.snapshot.params.keys())
                    || previous.params.get(&k) != self.snapshot.params.get(&k)
                    || !self.snapshot.writable(k)
                {
                    return PanelResponse::Handled;
                }
                self.row_focus = Some(k);
            }
        }
        // A load in flight: the panel is locked; only Close answers.
        if self.window.loading {
            if let PointerEvent::Down { x, y, .. } = ev {
                let on_close = self
                    .hits
                    .iter()
                    .any(|h| h.id.control == Control::PluginWindow(B::Close) && h.rect.contains(x + dx, y + dy));
                if on_close {
                    self.close(model);
                    return PanelResponse::Close;
                }
            }
            return PanelResponse::Handled;
        }
        // Spec panels recognise their own gestures (long presses, repeats, held looks, swipes,
        // graph handles, menus); chrome and popovers stay with rack's interaction.
        match ev {
            PointerEvent::Down { x, y, double } => {
                // Knobs follow Settings › CONTROLS MODE, read on each press (as the mixer's).
                let mode = rack::ControlsMode::of(&*model);
                self.interaction.controls_mode = mode;
                self.window.set_controls_mode(mode);
                let hits = std::mem::take(&mut self.hits);
                let taken = self.with_params(model, |w, p| w.panel_pointer_down(&hits, x + dx, y + dy, double, p));
                self.hits = hits;
                if taken {
                    self.panel_gesture = true;
                    self.refresh(model);
                    return PanelResponse::Handled;
                }
            }
            PointerEvent::Move { x, y, .. } if self.panel_gesture => {
                self.with_params(model, |w, p| w.panel_pointer_move(x + dx, y + dy, p));
                self.refresh(model);
                return PanelResponse::Handled;
            }
            PointerEvent::Up { x, y } if self.panel_gesture => {
                self.panel_gesture = false;
                self.with_params(model, |w, p| w.panel_pointer_up(x + dx, y + dy, p));
                self.refresh(model);
                return PanelResponse::Handled;
            }
            _ => {}
        }
        let actions = match ev {
            PointerEvent::Down { x, y, double } => self.interaction.pointer_down(&self.hits, x + dx, y + dy, double),
            PointerEvent::Move { x, y, fine } => self.interaction.pointer_move(x + dx, y + dy, fine),
            PointerEvent::Up { .. } => self.interaction.pointer_up(),
            PointerEvent::Wheel { .. } => return PanelResponse::Ignored,
        };
        if actions.is_empty() {
            return if matches!(ev, PointerEvent::Down { .. }) {
                PanelResponse::Handled
            } else {
                PanelResponse::Ignored
            };
        }
        let mut close = false;
        for a in &actions {
            if let Some(editable) = self.surface_editable {
                match a.id().control {
                    Control::PluginWindow(B::Close) => close = true,
                    Control::PluginParam(_) | Control::PluginStep(..) if editable => { self.apply(a, model); }
                    _ => {}
                }
                continue;
            }
            if a.id().strip != self.window.slot && matches!(a, Action::Tap(_) | Action::Toggle(_)) {
                // A ⋮ menu row: the mixer's.
                self.window.popover = None;
                self.mixer_actions.push(a.clone());
                continue;
            }
            match self.apply(a, model) {
                Some(WindowEvent::Close) => close = true,
                Some(WindowEvent::Button(b)) => self.button(b, model),
                _ => {}
            }
        }
        self.refresh(model);
        if close {
            self.close(model);
            return PanelResponse::Close;
        }
        PanelResponse::Handled
    }

    fn sync(&mut self, model: &mut dyn MixerModel) {
        // Live meters: the panel's VendorSpecific queries, polled read-only while it is open.
        if let (Some(slot), Some(e)) = (&self.engine, engine_mut(model)) {
            let queries = self.window.meter_queries();
            if !queries.is_empty() {
                let replies = self.meter_poll.poll(e.store(), &queries);
                let params = slot.view(e.store());
                for (q, data) in replies {
                    self.window.ingest_meter_reply(&q, &data, &params);
                }
            }
        }
        // Meter ballistics, touch-state timeouts, long presses and repeats run on the panel's clock.
        self.with_params(model, |w, p| w.tick(p));
        self.refresh(model);
    }

    fn take_mixer_actions(&mut self) -> Vec<Action> {
        std::mem::take(&mut self.mixer_actions)
    }

    fn open_menu(&mut self, which: &str) -> bool {
        if self.surface_editable.is_some() { return false; }
        self.window.popover = Some(match which {
            "assign" => B::Assign,
            "more" | "help" => B::More,
            _ => return false,
        });
        self.window.help_open = which == "help";
        true
    }

    /// Console's plug-in windows are independent windows: the mixer stays usable.
    fn modal(&self) -> bool {
        self.surface_editable.is_some()
    }

    /// A web GUI needs GTK and its bridge serviced every tick; an empty slot re-reads itself.
    fn live(&self) -> bool {
        matches!(self.window.content, Content::Web(_))
            || self.panel_gesture
            || self.window.animating(&self.snapshot)
            || (self.engine.is_some() && !self.window.meter_queries().is_empty())
            || self.engine.as_ref().is_some_and(EngineSlot::rereading)
    }
}

#[cfg(feature = "webview")]
mod web {
    use std::collections::BTreeMap;
    use std::sync::OnceLock;

    use plugin_ui::bridge::{BridgeEvent, BridgeServer};
    use plugin_ui::uanet::{ControlMap, UaNetBridge, scrape_control_ids};
    use plugin_ui::webview::{self, WebPanelWindow};
    use plugin_ui::{GuiQuery, LunaComponent, ParamSource, PluginSpecLibrary, PluginWindow};

    /// UA's GUI in a GTK top-level window and the bridge it talks to.
    pub struct WebHost {
        window: WebPanelWindow,
        server: BridgeServer,
        uanet: UaNetBridge,
    }

    fn gtk_ready() -> Result<(), String> {
        static INIT: OnceLock<Result<(), String>> = OnceLock::new();
        INIT.get_or_init(webview::init).clone()
    }

    impl WebHost {
        pub fn open(
            component: &LunaComponent,
            window: &PluginWindow,
            params: &dyn ParamSource,
            specs: Option<&PluginSpecLibrary>,
        ) -> Result<Self, String> {
            gtk_ready()?;
            let server = BridgeServer::bind(0).map_err(|e| e.to_string())?;
            let bundle = std::fs::read_to_string(component.html_dir.join("bundle.js")).unwrap_or_default();
            let spec = specs.and_then(|l| l.spec_for_effect(&window.effect_name));
            let meters = spec
                .as_ref()
                .and_then(|s| s.meter_sources.as_ref())
                .map(|m| m.keys().cloned().collect())
                .unwrap_or_default();
            let map = ControlMap::build(&scrape_control_ids(&bundle), params, &BTreeMap::new(), meters);
            // Console 1.3.1's keys (host, port, path, plugin_id); the bridge answers that path.
            let query = GuiQuery::console("127.0.0.1", server.port(), &window.slot, &component.id);
            let mut uanet = UaNetBridge::for_query(&query, map);
            if let Some(s) = &spec {
                uanet.defaults = s.parameters.iter().map(|p| (p.index, p.default_value.unwrap_or(0.0))).collect();
            }
            uanet.effect.preset_name = window.chrome.preset.clone();
            uanet.effect.power = window.chrome.power;
            let gui = WebPanelWindow::open(component, &query, &window.chrome.title, false)?;
            if window.scale != 100 {
                gui.set_scale(window.scale as f64 / 100.0);
            }
            Ok(Self { window: gui, server, uanet })
        }

        pub fn set_scale(&mut self, scale: f64) {
            self.window.set_scale(scale);
        }

        /// Pumps GTK, answers the GUI's frames and pushes value changes.
        pub fn service(&mut self, params: &mut dyn ParamSource, writes_enabled: bool) {
            webview::pump();
            self.uanet.writes_enabled = writes_enabled;
            for ev in self.server.poll() {
                if let BridgeEvent::Text(id, frame) = ev {
                    for reply in self.uanet.handle(&frame, params) {
                        self.server.send(id, &reply);
                    }
                }
            }
            for push in self.uanet.pushes(params) {
                self.server.broadcast(&push);
            }
        }

        pub fn close(self) {
            self.window.close();
            webview::pump();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    use houston::Resources;
    use rack::{Assets, PreviewMixer};

    fn assets() -> Assets {
        let r = Resources { root: PathBuf::from("/nonexistent"), console_version: None };
        Assets::from_parts(r.clone(), houston::Appearance::default(), Arc::new(ImageCache::new(r)))
    }

    fn fixture() -> EngineMixer {
        let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../ua-engine/tests/fixtures/apollo-x4-12.0.0.snapshot.json");
        EngineMixer::from_snapshot(path).expect("fixture")
    }

    /// The fixture with presets on in0's insert 2 (the Vitalizer): a factory file and a user
    /// folder.
    fn with_presets() -> EngineMixer {
        let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../ua-engine/tests/fixtures/apollo-x4-12.0.0.snapshot.json");
        let mut snap = ua_engine::Snapshot::load(path).expect("fixture");
        snap.tree.set_property(
            "/devices/0/inputs/0/effects/1/Preset",
            ua_engine::Property::from_json(
                &r#"{"type": "string", "value": "", "values": [
                    {"type": "file", "value": "Bright", "locked": true},
                    {"type": "folder", "value": "Mine", "children": [{"type": "file", "value": "Air"}]}]}"#
                    .parse::<ua_engine::Json>()
                    .unwrap(),
            ),
        );
        EngineMixer::new(ua_engine::Store::from_snapshot(snap))
    }

    fn press(panel: &mut Box<dyn Panel>, assets: &Assets, model: &mut EngineMixer, b: B) {
        let (w, h) = panel.size();
        let mut ui = Ui::new(assets);
        panel.build(&mut ui, Rect::new(0.0, 0.0, w, h));
        panel.build_popups(&mut ui, Rect::new(0.0, 0.0, w, h));
        let r = ui
            .hits
            .iter()
            .rev()
            .find(|h| h.id.control == Control::PluginWindow(b))
            .unwrap_or_else(|| panic!("no {b:?} hit"))
            .rect;
        let (x, y) = r.center();
        panel.pointer(PointerEvent::Down { x, y, double: false }, model);
        panel.pointer(PointerEvent::Up { x, y }, model);
    }

    #[test]
    fn toolbar_presets_step_load_and_open_the_browser() {
        let assets = assets();
        let mut hook = PluginUiHook::new(&assets.images);
        hook.scales = Rc::new(RefCell::new(PluginScales::default()));
        let mut model = with_presets();
        let mut panel = hook.on_open_plugin("in0", 1, &model).unwrap();
        assert!(panel.matches_plugin("in0", 1, &model));
        assert!(panel.matches_plugin("/devices/0/inputs/0", 1, &model));
        assert!(!panel.matches_plugin("in0", 0, &model));
        assert!(!panel.matches_plugin("in1", 1, &model));
        panel.sync(&mut model);
        let preset = |m: &EngineMixer| {
            m.store().value("/devices/0/inputs/0/effects/1/Preset").and_then(|v| v.as_str().map(str::to_owned))
        };
        // › steps from no preset to the first, then on (`set <effect>/Preset/value`, local while
        // read-only).
        press(&mut panel, &assets, &mut model, B::PresetNext);
        assert_eq!(preset(&model).as_deref(), Some("Bright"));
        press(&mut panel, &assets, &mut model, B::PresetNext);
        assert_eq!(preset(&model).as_deref(), Some("Mine/Air"));
        press(&mut panel, &assets, &mut model, B::PresetPrev);
        assert_eq!(preset(&model).as_deref(), Some("Bright"));
        // The presets field's menu lists them; a row loads it.
        press(&mut panel, &assets, &mut model, B::Presets);
        press(&mut panel, &assets, &mut model, B::PresetItem(1));
        assert_eq!(preset(&model).as_deref(), Some("Mine/Air"));
        // Preset Browser... hands the mixer the insert's PRESETS tab.
        press(&mut panel, &assets, &mut model, B::Presets);
        press(&mut panel, &assets, &mut model, B::PresetBrowser);
        let forwarded = panel.take_mixer_actions();
        assert!(
            matches!(&forwarded[..], [Action::Tap(id)] if id.control == Control::Menu(rack::menu::MenuCmd::Presets(PresetScope::Insert(1)))),
            "{forwarded:?}"
        );
        assert_eq!(model.store().writer().sent_count(), 0, "read-only by default");
    }

    #[test]
    fn resize_scales_the_window_and_is_remembered() {
        // Spec panels scale; the generic list does not, so this needs a spec folder.
        if plugin_ui::PluginSpecLibrary::locate().is_none() {
            eprintln!("skipped: no plug-in spec folder (set OA_PLUGIN_SPECS)");
            return;
        }
        let assets = assets();
        let mut hook = PluginUiHook::new(&assets.images);
        hook.scales = Rc::new(RefCell::new(PluginScales::default()));
        let mut model = with_presets();
        let mut panel = hook.on_open_plugin("in0", 1, &model).unwrap();
        panel.sync(&mut model);
        let (w0, h0) = panel.size();
        press(&mut panel, &assets, &mut model, B::More);
        press(&mut panel, &assets, &mut model, B::Scale(150));
        let (w1, h1) = panel.size();
        assert!(w1 > w0 && h1 > h0, "{w0}×{h0} → {w1}×{h1}");
        // A reopened window keeps it; Apply To All makes it everyone's.
        let again = hook.on_open_plugin("in0", 1, &model).unwrap();
        assert_eq!(again.size(), (w1, h1));
        press(&mut panel, &assets, &mut model, B::More);
        press(&mut panel, &assets, &mut model, B::ApplyToAll);
        assert_eq!(hook.scales.borrow().default, 150);
    }

    #[test]
    fn opens_loaded_slots_only() {
        let assets = assets();
        let mut hook = PluginUiHook::new(&assets.images);
        let model = fixture();
        assert!(hook.on_open_plugin("in0", 0, &model).is_none(), "empty slot");
        assert!(hook.on_open_plugin("in0", 1, &model).is_some(), "Vitalizer on in0 insert 2");
        assert!(hook.on_open_plugin("/devices/0/inputs/1/effects/0", 0, &model).is_none(), "not a strip id");
        assert!(hook.on_open_plugin("/devices/0/inputs/1", 0, &model).is_some(), "Curve Bender");
        // Preview data: loaded slots open offline (local values), empty ones don't.
        let preview = PreviewMixer::default();
        assert!(hook.on_open_plugin("in0", 1, &preview).is_some(), "preview Vitalizer");
        assert!(hook.on_open_plugin("in0", 3, &preview).is_none(), "preview empty slot");
    }

    #[test]
    fn offline_panel_edits_local_values() {
        let assets = assets();
        let mut hook = PluginUiHook::new(&assets.images);
        let mut model = PreviewMixer::default();
        let mut panel = hook.on_open_plugin("in2", 1, &model).expect("preview dbx 160");
        panel.sync(&mut model);
        let (w, h) = panel.size();
        let mut ui = Ui::new(&assets);
        panel.build(&mut ui, Rect::new(0.0, 0.0, w, h));
        let power =
            ui.hits.iter().find(|h| h.id.control == Control::PluginWindow(B::Power)).expect("power button").rect;
        let (x, y) = power.center();
        assert_eq!(panel.pointer(PointerEvent::Down { x, y, double: false }, &mut model), PanelResponse::Handled);
    }

    fn stock_slot() -> (InsertPaths, ua_engine::Tree) {
        use ua_engine::{Property, Tree};
        let slot = InsertPaths::from_slot("/devices/0/inputs/0/effects/0");
        let mut tree = Tree::new();
        for path in ["/NativePluginHosting", "/devices/0/DeviceOnline", "/devices/0/inputs/0/Active"] {
            tree.set_value(path, true.into());
        }
        tree.set_value("/devices/0/DeviceTypeID", "Apollo x4".into());
        tree.set_value("/devices/0/inputs/0/IOType", "Mic".into());
        tree.set_value(&slot.power(), true.into());
        tree.set_value(&slot.status(), "".into());
        tree.set_value(&slot.effect_instance(), 41.0.into());
        tree.set_value(&slot.effect_name(), "Gain".into());
        tree.set_property(&slot.load_id(), Property::from_json(
            &r#"{"readonly":true,"type":"string","value":""}"#.parse().unwrap()));
        tree.set_value(&slot.parameter(0).name(), "Drive".into());
        tree.set_property(&slot.parameter(0).normalized(), Property::from_json(
            &r#"{"type":"float","value":0.4}"#.parse().unwrap()));
        (slot, tree)
    }

    struct StockEditor {
        server: ua_engine::MockEngine,
        slot: InsertPaths,
        load: &'static str,
        m: EngineMixer,
        stack: crate::overlay::OverlayStack,
    }

    fn stock_editor() -> StockEditor {
        use std::time::{Duration, Instant};
        use ua_engine::{MockEngine, MockOptions, Property};

        let (slot, mut tree) = stock_slot();
        let load = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
        tree.set_value(&slot.load_id(), load.into());
        tree.set_value(&slot.latency(), 24.0.into());
        tree.set_value("/devices/0/inputs/0/preamps/0/Gain", 12.0.into());
        for i in 1..19 {
            tree.set_value(&slot.parameter(i).name(), "Meter".into());
            tree.set_property(&slot.parameter(i).normalized(), Property::from_json(
                &r#"{"type":"float","enabled":false,"value":0.1}"#.parse().unwrap()));
        }
        let mode = slot.parameter(19);
        tree.set_value(&mode.name(), "Mode".into());
        tree.set_property(&mode.normalized(), Property::from_json(
            &r#"{"type":"float","value":0.0}"#.parse().unwrap()));
        tree.set_property(&mode.step(), Property::from_json(
            &r#"{"type":"string","value":"A","values":["A","B","C"]}"#.parse().unwrap()));

        let server = MockEngine::start(tree, MockOptions::default()).unwrap();
        let mut m = EngineMixer::connect(server.endpoint(), true);
        m.select_panel_device(0);
        let deadline = Instant::now() + Duration::from_secs(10);
        let direct = loop {
            m.pump();
            if let Some(id) = inserts::direct_edit(&m, 0, &m.surface_inserts(0)) { break Action::Tap(id); }
            assert!(Instant::now() < deadline, "no published insert");
            std::thread::sleep(Duration::from_millis(5));
        };
        let assets = assets();
        let mut stack = crate::panel::overlays(&assets, &m);
        let mut view = rack::ViewState::default();
        let mut keys = crate::panel::Keyboard::default();
        keys.select_input(0);
        assert!(stack.route_panel(&mut m, &mut view, &mut keys, &direct));
        assert!(stack.dismiss_top(&mut m));
        assert!(!keys.clear(), "an editor must not leave the gain focused");
        assert!(stack.route_panel(&mut m, &mut view, &mut keys, &direct));
        let rev = m.store().node_revision();
        stack.sync(&mut m);
        while m.store().node_revision() == rev {
            m.pump();
            assert!(Instant::now() < deadline, "slot refresh");
            std::thread::sleep(Duration::from_millis(5));
        }
        StockEditor { server, slot, load, m, stack }
    }

    #[test]
    fn stock_modal_keeps_close_and_last_row_visible_after_resize() {
        use winit::keyboard::NamedKey::{ArrowRight, Tab};
        let StockEditor { server, mut stack, mut m, slot, load } = stock_editor();
        let assets = assets();
        let wide = Rect::new(0., 0., 960., 508.);
        let small = Rect::new(75., 58., 480., 300.);
        stack.build(&mut Ui::new(&assets), wide);
        stack.modal_key(Tab, true, false, &mut m);
        for area in [wide, small, Rect::new(80., 50., 308., 245.), wide] {
            stack.build(&mut Ui::new(&assets), area);
            for target in [Control::PluginWindow(B::Close), Control::PluginStep(19, 1)] {
                let r = stack.top_hits().iter().find(|h| h.id.control == target).unwrap().rect;
                assert!(r.x >= area.x && r.y >= area.y && r.max_x() <= area.max_x() && r.max_y() <= area.max_y(),
                    "{target:?} outside {area:?} at {r:?}");
            }
        }
        let (x, y) = small.center();
        stack.build(&mut Ui::new(&assets), small);
        for (lines, target) in [(100., Control::PluginParam(0)), (-100., Control::PluginStep(19, 1))] {
            stack.pointer(PointerEvent::Wheel { x, y, lines, fine: false }, &mut m);
            stack.build(&mut Ui::new(&assets), small);
            let r = stack.top_hits().iter().find(|h| h.id.control == target).unwrap().rect;
            assert!(r.y >= small.y && r.max_y() <= small.max_y());
        }
        stack.modal_key(Tab, true, false, &mut m);
        stack.build(&mut Ui::new(&assets), Rect::new(60., 80., 308., 60.));
        assert_eq!(stack.top_hits().len(), 1);
        stack.modal_key(ArrowRight, false, false, &mut m);
        assert_eq!(m.store().pending_plugin_value(&slot, load, 19), None);
        let close = &stack.top_hits()[0];
        assert_eq!(close.id.control, Control::PluginWindow(B::Close));
        let (x, y) = close.rect.center();
        stack.pointer(PointerEvent::Down { x, y, double: false }, &mut m);
        assert!(!stack.modal());
        assert!(server.raw_write_commands().is_empty());
    }

    #[test]
    fn stock_modal_resize_blocks_old_hits_and_arrows_until_rebuilt() {
        use winit::keyboard::NamedKey::{ArrowRight, Tab};
        let StockEditor { server, slot, load, mut stack, mut m } = stock_editor();
        let assets = assets();
        let area = Rect::new(0., 0., 256., 300.);
        stack.build(&mut Ui::new(&assets), area);
        stack.modal_key(Tab, true, false, &mut m);
        stack.build(&mut Ui::new(&assets), area);
        let (x, y) = stack.top_hits().iter().find(|h| h.id.control == Control::PluginStep(19, 1))
            .unwrap().rect.center();
        // Resized, before RedrawRequested. The old step is under the pointer.
        stack.cancel_modal_drag(&mut m);
        stack.invalidate_modal_geometry();
        stack.modal_key(ArrowRight, false, false, &mut m);
        let arrow = m.store().pending_plugin_value(&slot, load, 19);
        stack.pointer(PointerEvent::Down { x, y, double: false }, &mut m);
        let click = m.store().pending_plugin_value(&slot, load, 19);
        stack.pointer(PointerEvent::Up { x, y }, &mut m);
        assert_eq!((arrow, click), (None, None));
        assert!(server.raw_write_commands().is_empty());
        stack.build(&mut Ui::new(&assets), Rect::new(0., 0., 213., 300.));
        assert_eq!(stack.top_hits().len(), 1);
        stack.build(&mut Ui::new(&assets), area);
        stack.modal_key(Tab, true, false, &mut m);
        stack.modal_key(ArrowRight, false, false, &mut m);
        assert_eq!(m.store().pending_plugin_value(&slot, load, 19), Some(0.5));
        stack.cancel_modal_drag(&mut m);
        stack.invalidate_modal_geometry();
        assert!(stack.dismiss_top(&mut m));
    }

    #[test]
    fn stock_modal_arrows_follow_clicked_controls() {
        use winit::keyboard::NamedKey::{ArrowRight, Tab};
        let StockEditor { server: _server, slot, load, mut stack, mut m } = stock_editor();
        let assets = assets();
        let area = Rect::new(0., 0., 960., 508.);
        for (i, target, expected) in [(0, Control::PluginParam(0), 0.401), (19, Control::PluginStep(19, 1), 1.)] {
            if i == 19 { stack.modal_key(Tab, true, false, &mut m); }
            stack.build(&mut Ui::new(&assets), area);
            let (x, y) = stack.top_hits().iter().find(|h| h.id.control == target).unwrap().rect.center();
            stack.pointer(PointerEvent::Down { x, y, double: false }, &mut m);
            stack.pointer(PointerEvent::Up { x, y }, &mut m);
            stack.pointer(PointerEvent::Wheel { x, y, lines: 0., fine: false }, &mut m);
            stack.modal_key(ArrowRight, true, false, &mut m);
            assert_eq!(m.store().pending_plugin_value(&slot, load, i), Some(expected), "{target:?}");
        }
    }

    #[test]
    fn stock_modal_keys_scroll_skip_disabled_rows_and_stop_at_replacement() {
        use std::time::{Duration, Instant};
        use winit::keyboard::NamedKey::{ArrowRight, ArrowUp, Tab};
        let StockEditor { server, slot, load, mut stack, mut m } = stock_editor();
        let assets = assets();
        let area = Rect::new(0., 0., 960., 508.);
        let deadline = Instant::now() + Duration::from_secs(10);
        stack.build(&mut Ui::new(&assets), area);
        assert!(!stack.top_hits().iter().any(|h| matches!(h.id.control, Control::PluginStep(..))));
        stack.modal_key(Tab, true, false, &mut m);
        let mut ui = Ui::new(&assets);
        stack.build(&mut ui, area);
        let step = stack.top_hits().iter().find(|h| h.id.control == Control::PluginStep(19, 1)).unwrap();
        assert!(ui.list.items.iter().any(|item| matches!(item,
            rack::Draw::Fill { rect, .. } if rect.w == 3. && rect.y == step.rect.y)));
        stack.modal_key(ArrowRight, false, false, &mut m);
        assert_eq!(m.store().pending_plugin_value(&slot, load, 19), Some(0.5));
        stack.modal_key(Tab, false, false, &mut m);
        stack.build(&mut Ui::new(&assets), area);
        assert!(stack.top_hits().iter().any(|h| h.id.control == Control::PluginParam(0)));
        stack.modal_key(ArrowUp, true, true, &mut m);
        assert_eq!(m.store().pending_plugin_value(&slot, load, 0), None);
        stack.modal_key(Tab, false, false, &mut m); // Skip all the disabled meters.
        stack.build(&mut Ui::new(&assets), area);
        assert!(stack.top_hits().iter().any(|h| h.id.control == Control::PluginStep(19, 1)));
        stack.modal_key(Tab, true, false, &mut m);
        stack.modal_key(ArrowUp, true, false, &mut m);
        assert_eq!(m.store().pending_plugin_value(&slot, load, 0), Some(0.401));
        stack.cancel_modal_drag(&mut m);
        assert!(!stack.modal_key(ArrowUp, true, true, &mut m));
        assert_eq!(m.store().pending_plugin_value(&slot, load, 0), Some(0.401));

        // Neither a rounded echo nor a competing turn starts another edit.
        let path = slot.parameter(0).normalized();
        while m.store().pending_plugin_value(&slot, load, 0).is_some() {
            m.pump();
            assert!(Instant::now() < deadline, "parameter readback");
            std::thread::sleep(Duration::from_millis(5));
        }
        for value in [(0.401_f64 * 32768.).round() / 32768., 0.75] {
            server.push(&path, value);
            while m.store().value(&path).and_then(|v| v.as_f64()) != Some(value) {
                m.pump();
                assert!(Instant::now() < deadline, "parameter update");
                std::thread::sleep(Duration::from_millis(5));
            }
            stack.sync(&mut m);
            assert!(!stack.modal_key(ArrowUp, true, true, &mut m));
            assert_eq!(m.store().pending_plugin_value(&slot, load, 0), None);
        }
        stack.modal_key(ArrowUp, false, false, &mut m);
        assert_eq!(m.store().pending_plugin_value(&slot, load, 0), Some(0.76));
        let replacement = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
        server.push(&slot.load_id(), replacement);
        while m.store().native_plugin_load(&slot) != Some(replacement) {
            m.pump();
            assert!(Instant::now() < deadline, "replacement load");
            std::thread::sleep(Duration::from_millis(5));
        }
        assert!(!stack.modal_key(ArrowUp, true, true, &mut m));
        stack.modal_key(ArrowUp, true, false, &mut m);
        assert!(!stack.modal());
        assert_eq!(m.store().pending_plugin_value(&slot, replacement, 0), None);
        assert_eq!(m.store().retained_subscriptions().count(), 0);
    }

    #[test]
    fn stock_window_reopens_same_named_load_without_carrying_over_a_drag() {
        use crate::overlay::{OverlayStack, Routed};
        use std::time::{Duration, Instant};
        use ua_engine::{MockEngine, MockOptions};

        const FIRST: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
        const NEXT: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
        let (slot, tree) = stock_slot();
        let server = MockEngine::start(tree, MockOptions::default()).unwrap();
        let mut model = EngineMixer::connect(server.endpoint(), true);
        let deadline = Instant::now() + Duration::from_secs(10);
        let wait = |model: &mut EngineMixer, ready: &dyn Fn(&ua_engine::Store) -> bool| loop {
            model.pump();
            if ready(model.store()) { break; }
            assert!(Instant::now() < deadline, "timed out waiting for the stock window");
            std::thread::sleep(Duration::from_millis(5));
        };
        // A window opened before the first publication keeps its identity.
        wait(&mut model, &|s| s.property(&slot.load_id()).is_some());
        let mut hook = PluginUiHook::default();
        let mut panel = hook.on_open_plugin("in0", 0, &model).unwrap();
        let rev = model.store().node_revision();
        panel.sync(&mut model);
        wait(&mut model, &|s| s.node_revision() > rev);
        server.push(&slot.load_id(), FIRST);
        wait(&mut model, &|s| s.native_plugin_load(&slot) == Some(FIRST));
        assert!(panel.matches_plugin("in0", 0, &model));
        panel.sync(&mut model);
        model.store_mut().set_writes_enabled(false);
        assert!(panel.matches_plugin("in0", 0, &model));
        model.store_mut().set_writes_enabled(true);

        let assets = assets();
        let mut stack = OverlayStack::new(Box::new(hook));
        stack.push(panel);
        let layer = stack.top_layer_id().unwrap();
        let press = |stack: &mut OverlayStack, model: &mut EngineMixer| {
            stack.sync(model);
            stack.build(&mut Ui::new(&assets), Rect::new(0., 0., 1024., 768.));
            let (x, y) = stack.top_hits().iter().find(|h| h.id.control == Control::PluginParam(0))
                .expect("editable Drive control").rect.center();
            assert_eq!(stack.pointer(PointerEvent::Down { x, y, double: false }, model), Routed::Changed);
            PointerEvent::Move { x, y: y - 25., fine: false }
        };
        let old_move = press(&mut stack, &mut model);
        server.push(&slot.load_id(), NEXT);
        wait(&mut model, &|s| s.native_plugin_load(&slot) == Some(NEXT));
        stack.sync(&mut model);
        assert_eq!(stack.top_layer_id().as_deref(), Some(layer.as_str()));
        assert_eq!(stack.pointer(old_move, &mut model), Routed::ToMixer);

        let new_move = press(&mut stack, &mut model);
        assert_eq!(stack.pointer(new_move, &mut model), Routed::Changed);
        wait(&mut model, &|_| !server.raw_write_commands().is_empty());
        let writes = server.raw_write_commands();
        assert_eq!(writes.len(), 1, "{writes:?}");
        assert!(writes[0].starts_with(&format!("set {}/value?if_plugin={NEXT}&", slot.parameter(0).normalized())));
        assert!(stack.close(&layer, &mut model));
        assert_eq!(model.store().retained_subscriptions().count(), 0);
    }

    #[test]
    fn panel_reads_engine_and_writes_through_the_gate() {
        let assets = assets();
        let mut hook = PluginUiHook::new(&assets.images);
        let mut model = fixture();
        let mut panel = hook.on_open_plugin("in0", 1, &model).unwrap();
        panel.sync(&mut model);
        let (w, h) = panel.size();
        let mut ui = Ui::new(&assets);
        panel.build(&mut ui, Rect::new(100.0, 50.0, w, h));
        // The title and the engine-backed parameter list (spec panel or generic list).
        let texts: Vec<String> = ui
            .list
            .items
            .iter()
            .filter_map(|d| if let rack::Draw::Text { text, .. } = d { Some(text.clone()) } else { None })
            .collect();
        assert!(texts.iter().any(|t| t.ends_with(", Insert 2")), "{texts:?}");
        // Drag the first parameter drag target up by 100 pt: one gesture, local only (gate closed).
        let drag =
            ui.hits.iter().find(|h| matches!(h.id.control, Control::PluginParam(_))).cloned().expect("a parameter hit");
        let Control::PluginParam(k) = drag.id.control else { unreachable!() };
        let path = format!("{}/parameters/{k}/NormalizedValue", drag.id.strip);
        let before = model.store().value(&path).and_then(|v| v.as_f64()).unwrap();
        let (cx, cy) = drag.rect.center();
        for ev in [
            PointerEvent::Down { x: cx - 100.0, y: cy - 50.0, double: false },
            PointerEvent::Move { x: cx - 100.0, y: cy - 150.0, fine: false },
            PointerEvent::Up { x: cx - 100.0, y: cy - 150.0 },
        ] {
            assert_ne!(panel.pointer(ev, &mut model), PanelResponse::Ignored);
        }
        let after = model.store().value(&path).and_then(|v| v.as_f64()).unwrap();
        assert!(after > before || after == 1.0, "{before} → {after}");
        assert!(panel.matches_plugin("in0", 1, &model), "ordinary parameter edits keep the window");
        assert_eq!(model.store().writer().sent_count(), 0, "read-only by default");
        // Close releases the parameter subscriptions.
        let close = ui.hits.iter().find(|h| h.id.control == Control::PluginWindow(B::Close)).unwrap().rect;
        let (x, y) = close.center();
        assert!(model.store().retained_subscriptions().count() > 0);
        assert_eq!(
            panel.pointer(PointerEvent::Down { x: x - 100.0, y: y - 50.0, double: false }, &mut model),
            PanelResponse::Close
        );
        assert_eq!(model.store().retained_subscriptions().count(), 0);
    }
}
