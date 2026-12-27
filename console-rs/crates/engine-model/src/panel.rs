//! Physical controls exposed by a read-only panel observer. Device maps also
//! describe unmeasured inputs, virtual channels, unused meter lanes and DSP
//! defaults. Only an explicit report adds a field to this view. A temporary
//! null reading leaves the field in place but cannot enable an operation.

use super::{EngineMixer, PanelControl};
use ua_engine::{InputStrip, MeterPaths, Store, Value};

#[derive(Default)]
pub struct PanelSurface {
    revisions: (u64, u64),
    pub name: Option<String>,
    pub inputs: Vec<InputStrip>,
    pub outputs: Vec<PanelOutput>,
    pub headphones: usize,
    pub talkback: bool,
    pub alt: bool,
}

pub struct PanelOutput {
    pub base: String,
    pub name: String,
    pub knob: Option<PanelControl>,
    pub meters: Vec<MeterPaths>,
    pub switches: bool,
}

impl PanelSurface {
    // Metadata belongs to a tree, not to an individual meter frame.
    // Rebuild on replacement even if all numeric channel paths are reused.
    pub(super) fn refresh(&mut self, store: &Store) {
        let revisions = (store.tree_revision(), store.topology_revision());
        if self.revisions == revisions { return; }
        *self = Self { revisions, ..Self::default() };
        let tree = store.tree();
        let Some(t) = store.topology_for_device(0) else { return };
        if tree.value("/devices/0/PanelReadOnly").and_then(Value::as_bool) != Some(true) { return; }
        self.name = t.device_name.clone();
        self.talkback = tree.panel_reports(&t.talkback.on());
        self.alt = tree.panel_reports("/devices/0/AltMonSelection");
        let reported = |base: &str, keys: &[&str]| {
            keys.iter().any(|key| tree.panel_reports(&format!("{base}/{key}")))
        };
        self.inputs = t.all_inputs.iter().filter(|s| {
            s.preamp.as_ref().is_some_and(|p| {
                reported(&p.base, &["Gain", "48V", "Pad", "LowCut", "Phase", "HiZ"])
            }) || reported(&s.base, &["IOType", "Stereo", "DirectMonitor"])
                || s.meters.iter().any(|m| tree.panel_reports(&m.level()))
        }).cloned().collect();

        for index in tree.indices("/devices/0/outputs") {
            let base = format!("/devices/0/outputs/{index}");
            let meters: Vec<_> = tree.children(&format!("{base}/meters")).iter().take(2)
                .map(|k| MeterPaths::new(format!("{base}/meters/{k}")))
                .filter(|m| tree.panel_reports(&m.level())).collect();
            // A selected-on-front flag alone can be an alias of a physical
            // output, e.g. CUE 1 mirroring the headphone jack.
            let switches = reported(&base, &["Mute", "DimOn", "MixToMono"]);
            if meters.is_empty() && !switches && !tree.panel_reports(&format!("{base}/CRMonitorLevel")) {
                continue;
            }
            let knob = if t.monitor.as_ref().is_some_and(|m| m.index == index) {
                Some(PanelControl::Level)
            } else {
                t.headphones.iter().find(|hp| hp.index == index).map(|hp| PanelControl::Headphones(hp.number))
            };
            let name = tree.value(&format!("{base}/Name")).and_then(Value::as_str)
                .filter(|s| !s.is_empty()).map(str::to_owned)
                .unwrap_or_else(|| format!("OUT {}", index.saturating_add(1)));
            if matches!(knob, Some(PanelControl::Headphones(_))) { self.headphones += 1; }
            self.outputs.push(PanelOutput { base, name, knob, meters, switches });
        }
        self.outputs.sort_by_key(|out| match out.knob {
            Some(PanelControl::Level) => 0,
            Some(PanelControl::Headphones(_)) => 1,
            _ => 2,
        });
    }
}

impl EngineMixer {
    pub fn panel_reports(&self, path: &str) -> bool {
        self.store.tree().panel_reports(path)
    }

    pub fn panel_surface(&self) -> &PanelSurface {
        &self.panel_surface
    }

    pub(super) fn panel_ready(&self) -> bool {
        // Never loosen the monitor contract of an existing owner. The
        // standalone panel can also show read-only observers without a MON.
        if self.is_twin() || !self.panel_only {
            return self.twin_monitor_ready();
        }
        let panel = self.panel_surface();
        !panel.inputs.is_empty() || !panel.outputs.is_empty() || panel.talkback || panel.alt
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ua_engine::{Property, Snapshot, Tree};

    fn reported(tree: &mut Tree, path: &str, value: Value) {
        let mut p = Property::with_value(value);
        p.extra.insert("panel_readback".into(), true.into());
        tree.set_property(path, p);
    }

    fn panel(tree: Tree) -> EngineMixer {
        let mut mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        mixer.panel_only = true;
        mixer
    }

    #[test]
    fn a_replacement_with_the_same_channel_paths_can_drop_capabilities() {
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        let path = "/devices/0/inputs/0/preamps/0/Gain";
        reported(&mut tree, path, 40.0.into());
        let mut mixer = panel(tree.clone());
        assert_eq!(mixer.panel_surface().inputs.len(), 1);
        tree.set_property(path, Property::with_value(40.0.into()));
        mixer.store_mut().load(Snapshot::new(tree, Default::default()));
        mixer.pump();
        assert!(mixer.panel_surface().inputs.is_empty());
        assert!(!mixer.panel_ready());
    }

    #[test]
    fn only_measured_strips_on_the_observed_device_are_present() {
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        tree.set_value("/devices/0/inputs/0/preamps/0/Gain", 60.0.into());
        tree.set_value("/devices/0/inputs/1/IOType", "Virtual".into());
        reported(&mut tree, "/devices/1/inputs/3/preamps/0/Gain", 55.0.into());
        for i in [2, 3, 5, 6] {
            let base = format!("/devices/0/inputs/{i}");
            reported(&mut tree, &format!("{base}/preamps/0/Gain"), Value::Null);
            reported(&mut tree, &format!("{base}/Stereo"), true.into());
        }
        reported(&mut tree, "/devices/0/inputs/8/meters/0/MeterLevel", (-33.0).into());
        let mixer = panel(tree);
        let surface = mixer.panel_surface();
        assert_eq!(surface.inputs.iter().map(|s| s.index).collect::<Vec<_>>(), [2, 3, 5, 6, 8]);
        assert!(surface.inputs.last().unwrap().preamp.is_none());
        assert!(surface.outputs.is_empty());
        assert!(mixer.panel_ready());
        assert!(mixer.panel_reports("/devices/0/inputs/2/preamps/0/Gain"));
        assert!(!mixer.panel_reports("/devices/0/inputs/0/preamps/0/Gain"));
    }

    #[test]
    fn outputs_follow_reported_roles_including_multiple_headphones_and_meter_only_rows() {
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        tree.set_value("/devices/0/outputs/0/CRMonitorLevel", (-16.0).into());
        reported(&mut tree, "/devices/0/outputs/2/SelectedOnFront", true.into());
        reported(&mut tree, "/devices/0/outputs/3/meters/0/MeterLevel", Value::Null);
        for n in [7, 11] {
            let base = format!("/devices/0/outputs/{n}");
            tree.set_value(&format!("{base}/IOType"), "Headphone".into());
            reported(&mut tree, &format!("{base}/CRMonitorLevel"), (-40.0).into());
        }
        reported(&mut tree, "/devices/0/outputs/21/CRMonitorLevel", (-48.0).into());
        reported(&mut tree, "/devices/0/outputs/21/Mute", true.into());
        let mixer = panel(tree);
        let surface = mixer.panel_surface();
        let outputs = &surface.outputs;
        assert_eq!(outputs.iter().map(|o| o.knob).collect::<Vec<_>>(),
            [Some(PanelControl::Level), Some(PanelControl::Headphones(1)),
             Some(PanelControl::Headphones(2)), None]);
        assert!(outputs[0].switches && !outputs[1].switches);
        assert_eq!(outputs[2].base, "/devices/0/outputs/11");
        assert_eq!(outputs[3].meters[0].base, "/devices/0/outputs/3/meters/0");
        assert!(surface.inputs.is_empty() && !surface.talkback && !surface.alt);
    }
}
