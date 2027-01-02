//! Bypass rebuilds the DSP chain. Retain the last face as a read-only
//! preview until the owner publishes the replacement editor. A fresh
//! generation always starts with fresh hit IDs and no gesture state.
use super::*;

pub(super) struct Change {
    session: u64,
    chain: Vec<(String, bool)>,
    incomplete: bool,
    // Keep a refused toggle read-only until the owner reopens the strip.
    declined: bool,
    started: Instant,
    preview: InputEditor<'static>,
}

enum Receipt<'a> {
    Pending,
    Confirmed(InputEditor<'a>),
}

// "Bypassed" explains why parameter edits are disabled. The strip
// independently authorizes resume and can withhold it for placement.
pub(super) fn editable(fx: InputEditor) -> bool {
    !fx.pending && (fx.reason.is_none() || (fx.bypassed && fx.reason == Some("Bypassed")))
}

pub(super) fn key(fx: InputEditor) -> String {
    let op = if fx.bypassed { "resume" } else { "bypass" };
    match fx.slot {
        Some(i) => format!("{i} {op}"),
        None => op.to_owned(),
    }
}

impl Change {
    pub fn begin(model: &dyn MixerModel, e: &Editor, id: &ControlId, anchor: &ControlId) -> Option<Self> {
        let mixer = observer(model)?;
        let desktop = mixer.desktop()?;
        if *anchor.strip != desktop.input_menu_id() || *id.strip != desktop.id() {
            return None;
        }
        let fx = current(mixer, e.input, e.generation)?;
        let bank = desktop.input_fx(e.input)?;
        let key = key(fx);
        if !editable(fx)
            || e.submitted.is_some()
            || !bank.allows(&key)
            || *id != action(&desktop.id(), &format!("input-fx {} {key}", e.input))
        {
            return None;
        }
        Some(Self {
            session: desktop.control_session()?,
            incomplete: bank.incomplete,
            declined: false,
            chain: bank.slots.iter().flatten().map(|s| (s.active.to_owned(), s.bypassed)).collect(),
            started: Instant::now(),
            preview: InputEditor {
                mode: if fx.mode == "REC" { "REC" } else { "MON" },
                reason: None,
                pending: true,
                generation: fx.generation,
                effect: fx.effect,
                positions: fx.positions,
                bypassed: fx.bypassed,
                slot: fx.slot,
                needle: fx.needle,
                sample: fx.sample,
                alert: None,
                neve_meter: fx.neve_meter,
            },
        })
    }

    fn resolve<'a>(&self, bank: &InputFx<'a>, session: u64) -> Option<Receipt<'a>> {
        let old = self.preview;
        if session != self.session || bank.unknown || (!self.declined && self.started.elapsed() > Duration::from_secs(5)) {
            return None;
        }
        let (key, editor) = match (old.slot, &bank.slots) {
            (Some(i), Some(slots)) => (slots.get(i)?.active, slots[i].editor),
            (None, None) => (bank.active?, bank.editor),
            _ => return None,
        };
        let (name, mode) = key.rsplit_once('-')?;
        if InputEffect::lookup(name)? != old.effect || !mode.eq_ignore_ascii_case(old.mode) {
            return None;
        }
        if bank.state == InputFxState::Pending {
            return (!self.declined).then_some(Receipt::Pending);
        }
        // Releasing DSP can temporarily bypass the entire chain. Once
        // settled, only the targeted slot may change. In particular a move
        // of a duplicate title can mimic a successful power request.
        if let Some(slots) = &bank.slots {
            if slots.len() != self.chain.len()
                || slots.iter().zip(&self.chain).enumerate().any(|(i, (s, (name, bypassed)))| {
                    s.active != name.as_str()
                        || (Some(i) != old.slot
                            && (s.bypassed != *bypassed || s.editor.is_some_and(|e| e.generation == old.generation)))
                })
            {
                return None;
            }
        }
        let confirmed = editor?;
        if confirmed.bypassed == old.bypassed {
            if confirmed.generation != old.generation || confirmed.positions != old.positions {
                return None;
            }
            if self.declined || bank.state == InputFxState::Declined {
                return Some(Receipt::Confirmed(confirmed));
            }
            return Some(Receipt::Pending);
        }
        if self.declined { return None; }
        // After a partial restore the owner rebuilds from the intended
        // settings, which may differ from the last live knob positions.
        let restored = self.incomplete
            && !bank.incomplete
            && confirmed.generation > old.generation
            && confirmed.positions.len() == old.positions.len();
        (bank.state == InputFxState::Idle && (confirmed.positions == old.positions || restored))
            .then_some(Receipt::Confirmed(confirmed))
    }
}

impl Overlay {
    // Update the anchor before building the frame, so the normal presence
    // and authority checks still run against the newly published strip.
    pub fn sync_power(&mut self, model: &dyn MixerModel, anchor: &mut Option<ControlId>) {
        let Some(mut change) = self.power.take() else { return };
        let Some(e) = self.editor.as_ref() else { return };
        if anchor.as_ref().and_then(identity) != Some((e.input, e.generation)) {
            return;
        }
        let Some(desktop) = observer(model).filter(|m| m.panel_live()).and_then(|m| m.desktop()) else { return };
        let Some(session) = desktop.control_session() else { return };
        let Some(bank) = desktop.input_fx(e.input) else { return };
        match change.resolve(&bank, session) {
            None => (),
            Some(Receipt::Pending) => self.power = Some(change),
            Some(Receipt::Confirmed(next)) => {
                *anchor =
                    Some(action(&desktop.input_menu_id(), &format!("input-edit {} {}", e.input, next.generation)));
                if bank.state == InputFxState::Declined {
                    // A refusal removes the strip's hit targets while the
                    // confirmed instance and positions remain unchanged.
                    change.declined = true;
                    self.power = Some(change);
                    return;
                }
                if change.declined { return; }
                let mut fresh = Editor::new(e.input, next);
                fresh.options.supplemental = e.options.supplemental;
                if e.options.custom {
                    fresh.options.custom = true;
                    if let Some((panel, _)) = &mut fresh.legacy {
                        panel.set_artwork(false);
                    }
                }
                self.editor = Some(fresh);
            }
        }
    }

    pub(super) fn preview<'a>(&self, anchor: &ControlId, mixer: &'a EngineMixer) -> Option<(usize, InputEditor<'a>)> {
        let e = self.editor.as_ref()?;
        let change = self.power.as_ref()?;
        if identity(anchor)? != (e.input, e.generation) { return None; }
        let fx = if change.declined { current(mixer, e.input, e.generation)? } else { change.preview };
        Some((e.input, fx))
    }

    pub(super) fn switching(&self) -> bool {
        self.power.as_ref().is_some_and(|change| !change.declined)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use engine_model::InputSlot;

    #[test]
    fn refused_enable_preserves_only_the_same_confirmed_bypassed_editor() {
        let alert = Some(("DSP capacity exceeded", "Direct dry · Record dry"));
        for pos in [None, Some(0)] {
            let before = InputEditor { slot: pos, bypassed: true, reason: Some("Bypassed"),
                needle: None, ..super::super::tests::FX };
            let mut change = Change {
                session: 8,
                incomplete: false,
                declined: false,
                started: Instant::now(),
                preview: InputEditor { pending: true, ..before },
                chain: pos.map(|_| vec![("1176-mon".into(), true)]).unwrap_or_default(),
            };
            let report = InputEditor { alert, ..before };
            let mut bank = InputFx {
                alert,
                slots: pos.map(|_| vec![InputSlot { active: "1176-mon", bypassed: true, editor: Some(report) }]),
                active: Some("1176-mon"), mode: Some("mon"), bypassed: true,
                editor: Some(report), state: InputFxState::Declined, reason: Some("Insufficient DSP capacity"),
                placement_reason: None, adjusting: false, saved: None, incomplete: false, unknown: false, choices: vec![],
            };
            assert!(matches!(change.resolve(&bank, 8), Some(Receipt::Confirmed(x)) if x == report));
            assert!(!bank.allows(&key(report)));
            change.declined = true;
            bank.state = InputFxState::Idle;
            bank.reason = None;
            assert!(matches!(change.resolve(&bank, 8), Some(Receipt::Confirmed(x)) if x == report));
            assert!(bank.allows(&key(report)));
            assert!(change.resolve(&bank, 9).is_none());
            let stale = match bank.slots.as_mut() {
                Some(slots) => slots[0].editor.as_mut().unwrap(),
                None => bank.editor.as_mut().unwrap(),
            };
            stale.generation += 1;
            assert!(change.resolve(&bank, 8).is_none());
        }
    }

    #[test]
    fn only_a_matching_power_receipt_can_reopen_a_rebuilt_slot() {
        let preview = InputEditor { slot: Some(1), pending: true, ..super::super::tests::FX };
        let mut change = Change {
            session: 8,
            incomplete: false,
            declined: false,
            started: Instant::now(),
            preview,
            chain: vec![("1176-mon".into(), true), ("1176-mon".into(), false)],
        };
        let fresh = InputEditor { generation: 18, pending: false, bypassed: true, ..preview };
        let slot = InputSlot { active: "1176-mon", bypassed: true, editor: Some(fresh) };
        let mut bank = InputFx {
            alert: None,
            slots: Some(vec![slot, slot]),
            active: Some("1176-mon"),
            mode: Some("mon"),
            bypassed: true,
            editor: None,
            state: InputFxState::Pending,
            reason: None,
            placement_reason: None,
            adjusting: false,
            saved: None,
            incomplete: false,
            unknown: false,
            choices: vec![],
        };
        assert!(matches!(change.resolve(&bank, 8), Some(Receipt::Pending)));
        bank.state = InputFxState::Idle;
        assert!(matches!(change.resolve(&bank, 8), Some(Receipt::Confirmed(e)) if e == fresh));
        assert!(change.resolve(&bank, 9).is_none());

        // Only a completed rebuild of a previously incomplete chain may
        // replace the live positions with the owner's intended settings.
        let mut intended = fresh;
        intended.positions[0] = 0;
        bank.slots.as_mut().unwrap()[1].editor = Some(intended);
        assert!(change.resolve(&bank, 8).is_none());
        change.incomplete = true;
        assert!(matches!(change.resolve(&bank, 8), Some(Receipt::Confirmed(e)) if e == intended));
        bank.incomplete = true;
        assert!(change.resolve(&bank, 8).is_none());
        bank.incomplete = false;
        bank.slots.as_mut().unwrap()[1].editor = Some(InputEditor { generation: preview.generation, ..intended });
        assert!(change.resolve(&bank, 8).is_none());
        bank.slots.as_mut().unwrap()[1].editor = Some(intended);

        let moved = InputSlot {
            bypassed: false,
            editor: Some(InputEditor { slot: Some(0), pending: false, ..preview }),
            ..slot
        };
        bank.slots.as_mut().unwrap()[0] = moved;
        assert!(change.resolve(&bank, 8).is_none());
        bank.slots.as_mut().unwrap()[0] = InputSlot { editor: None, ..moved };
        assert!(change.resolve(&bank, 8).is_none());
        bank.slots.as_mut().unwrap()[0] = slot;
        bank.unknown = true;
        assert!(change.resolve(&bank, 8).is_none());
        bank.unknown = false;
        bank.slots.as_mut().unwrap()[1].active = "1176-rec";
        assert!(change.resolve(&bank, 8).is_none());
        bank.slots.as_mut().unwrap()[1].active = "raw-mon";
        assert!(change.resolve(&bank, 8).is_none());
        bank.slots.as_mut().unwrap().pop();
        assert!(change.resolve(&bank, 8).is_none());
    }
}
