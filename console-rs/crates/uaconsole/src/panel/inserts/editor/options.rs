//! Local presentation choices never become parameter writes. For power, reuse
//! the exact action the owner made available on this strip in this frame.
use super::*;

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

    pub(super) fn option(&mut self, event: &Action) -> bool {
        let Action::Tap(ControlId { control: Control::Desktop(name), .. }) = event else { return false };
        match &**name {
            "options" => self.options.open = !self.options.open,
            "input-body" if self.options.open => self.options.open = false,
            "artwork" if self.options.open && self.available_art() => {
                self.options.custom = if let Some((panel, _)) = &mut self.legacy {
                    panel.set_artwork(self.options.custom);
                    !panel.has_artwork()
                } else {
                    !self.options.custom
                };
                self.options.open = false;
            }
            "supplemental" if self.options.open => {
                self.options.supplemental = !self.options.supplemental;
                self.options.open = false;
            }
            _ => return false,
        }
        self.drag = None;
        true
    }
    pub(super) fn draw_options(&self, ui: &mut Ui, close: Rect, face: Rect, fx: InputEditor) {
        let button = Rect::new(close.x - 85., close.y, 81., close.h);
        let open = self.options.open;
        // Keep the backdrop and body. A press on a covered control
        // dismisses the menu without starting a gesture.
        if open {
            ui.hits.truncate(2);
        }
        ui.fill(button, if open { LINE } else { BASE });
        fit_label(ui, button, if open { "Options ▴" } else { "Options ▾" }, 13., TEXT, Align::Center);
        ui.hit(button, action(&self.target, "options"), HitKind::Tap);
        if !open {
            return;
        }
        let art = self.available_art();
        let supplemental = !self.options.custom && (self.artwork.is_some() || self.strip.is_some());
        let count = usize::from(art) + usize::from(supplemental) + usize::from(self.options.show_power);
        let w = 192_f32.min(face.w);
        let height = 30_f32.min((face.h + 24.) / count.max(1) as f32);
        let mut row = Rect::new(face.max_x() - w, face.y, w, height);
        let mut item = |name: &str, selected, id| {
            ui.fill(row, LINE);
            ui.fill(row.inset(1., 1., 1., 1.), if selected { CARD } else { BASE });
            fit_label(ui, row.inset(10., 0., 8., 0.), name, 13., if selected { GREEN } else { TEXT }, Align::Left);
            ui.hit(row, id, HitKind::Tap);
            row.y += height;
        };
        if art {
            item(
                if self.options.custom { "UA PANEL   Off" } else { "UA PANEL   On" },
                !self.options.custom,
                action(&self.target, "artwork"),
            );
        }
        if supplemental {
            item(
                if self.options.supplemental { "Hide controls" } else { "Show controls" },
                self.options.supplemental,
                action(&self.target, "supplemental"),
            );
        }
        let caption = if fx.bypassed { "Enable" } else { "Bypass" };
        if let Some(id) = &self.options.power {
            item(caption, false, power_id(&self.target, id));
        } else if self.options.show_power {
            ui.fill(row, BASE);
            fit_label(ui, row.inset(10., 0., 8., 0.), caption, 13., DIM, Align::Left);
        }
    }
}
