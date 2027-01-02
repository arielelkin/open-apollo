//! Local presentation choices never become parameter writes. For power, reuse
//! the exact action the owner made available on this strip in this frame.
use super::*;

pub(super) const FOOTER: f32 = 26.;
const ROW: f32 = 32.;

#[derive(Default)]
pub(super) struct Options {
    pub open: bool,
    pub custom: bool,
    pub supplemental: bool,
    pub power: Option<ControlId>,
    pub show_power: bool,
}

// Keep the target and the strip revision in the hit. Stale touches must
// never fall through to the mixer's ordinary input-fx route.
pub(super) fn power_id(target: &str, strip: &ControlId) -> ControlId {
    action(target, &format!("power {}", strip.strip))
}

impl Options {
    pub fn bind_power(&mut self, hits: &[Hit], input: usize, fx: InputEditor) {
        let name = format!("input-fx {input} {}", power::key(fx));
        self.power = hits
            .iter()
            .find(|h| {
                matches!(
                    &h.id.control, Control::Desktop(command) if **command == name
                )
            })
            .map(|h| h.id.clone());
        self.show_power |= self.power.is_some();
    }
}

impl Overlay {
    pub fn close_options(&mut self) -> bool {
        self.editor.as_mut().is_some_and(|e| std::mem::take(&mut e.options.open))
    }
}

impl Editor {
    pub(super) fn available_art(&self) -> bool {
        self.artwork.is_some()
            || self.strip.is_some()
            || self.neve.is_some()
            || self.legacy.as_ref().is_some_and(|(panel, _)| panel.has_artwork() || self.options.custom)
    }

    pub(super) fn original(&self) -> bool {
        !self.options.custom && self.available_art()
    }

    fn offers_controls(&self) -> bool {
        self.original() && (self.artwork.is_some() || self.strip.is_some())
    }

    pub(super) fn options_height(&self) -> f32 {
        if !self.options.open {
            0.
        } else if self.offers_controls() || self.options.show_power {
            ROW * 2.
        } else {
            ROW
        }
    }

    pub(super) fn option(&mut self, event: &Action) -> bool {
        let Action::Tap(ControlId { control: Control::Desktop(name), .. }) = event else { return false };
        match &**name {
            "options" => self.options.open = !self.options.open,
            "input-body" if self.options.open => self.options.open = false,
            "original" | "open-apollo" if self.options.open => {
                let custom = &**name == "open-apollo";
                if !self.available_art() || self.options.custom == custom {
                    return true;
                }
                if let Some((panel, _)) = &mut self.legacy {
                    panel.set_artwork(!custom);
                }
                self.options.custom = custom;
            }
            "supplemental" if self.options.open && self.offers_controls() => {
                self.options.supplemental = !self.options.supplemental;
                self.options.open = false;
            }
            _ => return false,
        }
        self.drag = None;
        true
    }

    pub(super) fn draw_options(&self, ui: &mut Ui, area: Rect, footer: Rect, fx: InputEditor, uncertain: bool) {
        let open = self.options.open;
        let button = Rect::new(footer.x + 4., footer.y + 2., 86_f32.min(footer.w - 8.), FOOTER - 4.);
        ui.fill(button, if open { LINE } else { BASE });
        fit_label(ui, button, if open { "Options ▴" } else { "Options ▾" }, 13., TEXT, Align::Center);
        ui.hit(button, action(&self.target, "options"), HitKind::Tap);
        // Keep both lines available for diagnostics. The header carries
        // bypass state, qualified as historical if the signal was lost.
        let notice = fx.alert.or_else(|| {
            if fx.reason == Some("DSP disconnected") {
                Some(("DSP disconnected", "Signal unknown"))
            } else {
                (fx.bypassed && !uncertain).then_some(("Plug-in deactivated", ""))
            }
        });
        if let Some((message, signal)) = notice {
            let rect = footer.inset(97., 0., 5., footer.h - FOOTER);
            let tint = alert_tint(message);
            if signal.is_empty() || rect.w < 355. {
                let half = Rect { h: FOOTER / 2., ..rect };
                fit_label(ui, if signal.is_empty() { rect } else { half }, message, 13., tint, Align::Left);
                fit_label(ui, Rect { y: half.max_y(), ..half }, signal, 11., TEXT, Align::Left);
            } else {
                fit_label(ui, Rect { w: 168., ..rect }, message, 13., tint, Align::Left);
                fit_label(ui, rect.inset(174., 0., 0., 0.), signal, 12., TEXT, Align::Left);
            }
        }
        if !open {
            return;
        }

        let panel = footer.inset(0., FOOTER, 0., 0.);
        ui.fill(panel, BASE);
        let row = Rect { h: ROW, ..panel }.inset(8., 3., 8., 3.);
        let caption = Rect { w: 88_f32.min(row.w * 0.34), ..row };
        fit_label(ui, caption, "Appearance", 13., TEXT, Align::Left);
        let w = ((row.w - caption.w) / 2.).min(106.);
        let original = self.original();
        for (i, label, name, selected, enabled) in [
            (0., "Original", "original", original, self.available_art()),
            (1., "Open Apollo", "open-apollo", !original, true),
        ] {
            let rect = Rect::new(caption.max_x() + i * w, row.y, w, row.h);
            ui.fill(rect, LINE);
            ui.fill(rect.inset(1., 1., 1., 1.), if selected { GREEN } else { CARD });
            let tint = if selected {
                BASE
            } else if enabled {
                TEXT
            } else {
                DIM
            };
            fit_label(ui, rect, label, 13., tint, Align::Center);
            if enabled {
                ui.hit(rect, action(&self.target, name), HitKind::Tap);
            }
        }

        let mut item = row.offset(0., ROW);
        item.w = (row.w * 0.5 - 3.).min(122.);
        if self.offers_controls() {
            let label = if self.options.supplemental { "Hide controls" } else { "Show controls" };
            ui.fill(item, LINE);
            // This action closes the drawer. Test the space it will leave.
            let fits = self.options.supplemental
                || self.artwork.as_ref().is_none_or(|p| catalog::artwork_size(p, fx, area).is_some());
            fit_label(ui, item, label, 13., if fits { TEXT } else { DIM }, Align::Center);
            if fits {
                ui.hit(item, action(&self.target, "supplemental"), HitKind::Tap);
            }
            item.x += item.w + 6.;
        }
        if self.options.show_power {
            let label = if fx.bypassed { "Enable" } else { "Bypass" };
            let tint = if let Some(id) = &self.options.power {
                ui.hit(item, power_id(&self.target, id), HitKind::Tap);
                TEXT
            } else {
                DIM
            };
            ui.fill(item, LINE);
            fit_label(ui, item, label, 13., tint, Align::Center);
        }
    }
}
