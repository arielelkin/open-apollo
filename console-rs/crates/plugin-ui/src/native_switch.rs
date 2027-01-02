//! Artwork for the host's global bypass. The imported ordinal is local to
//! MockParams. It is never a host control index or a destination for edits.
use crate::artwork::{Sprite, blit};
use crate::spec::ElementKind::{Filmstrip, Switch, Zone};
use crate::spec::{ActionKind, FrameSourceKind};
use crate::{MockParams, ParamSource, PluginPanel, PluginSpecLibrary};
use houston::{ImageData, Rect};
use rack::{Assets, Frame};
use std::sync::Arc;
use tiny_skia::{Pixmap, Transform};

pub(crate) struct NativeSwitch {
    ordinal: u16,
    inverted: bool,
    switch: Layer,
    lamp: Option<Layer>,
    buttons: Option<MeterButtons>,
}

struct Layer {
    rect: Rect,
    sprite: Arc<ImageData>,
    frames: [Frame; 2],
}

struct MeterButtons {
    off: Rect,
    gr: Rect,
}

// On the 1176, OFF disables processing. GR restores the normal active
// display. The two output reference settings are not host bypass actions.
fn meter_buttons(panel: &PluginPanel, index: usize, legacy: bool) -> Option<MeterButtons> {
    let spec = &panel.spec;
    let bank = &spec.elements[index];
    let source = bank.frame_source.as_ref()?;
    let mapped = if legacy {
        source.kind == FrameSourceKind::Table && source.params.as_deref() == Some(&[5])
    } else {
        source.kind == FrameSourceKind::Param && source.param == Some(5)
    };
    if bank.kind != Filmstrip || !mapped || spec.parameter(5)?.name != "Meter" {
        return None;
    }
    let params = MockParams::from_spec(spec);
    if panel.steps(5, &params) != 4 || panel.step_labels(5, &params) != ["OFF", "+4", "+8", "GR"] {
        return None;
    }
    let button = |id: &str, value: f64| {
        let mut matches = spec.elements.iter().filter(|e| e.id == id);
        let el = matches.next()?;
        let action = el.action.as_ref()?;
        let rect = el.rect();
        let bounds = bank.rect();
        (matches.next().is_none()
            && el.kind == Zone
            && el.param == Some(5)
            && action.kind == ActionKind::Set
            && action.param == Some(5)
            && action.value == Some(value)
            && panel.opacity(el, &params) == 1.
            && rect.w > 0.
            && rect.h > 0.
            && rect.x >= bounds.x
            && rect.y >= bounds.y
            && rect.max_x() <= bounds.max_x()
            && rect.max_y() <= bounds.max_y())
        .then_some(rect)
    };
    let off = button(if legacy { "zone-13-meter-bank" } else { "meter_off-button" }, 0.)?;
    let gr = button(if legacy { "zone-16-meter-bank" } else { "meter_gr-button" }, 1.)?;
    (gr.max_y() <= off.y).then_some(MeterButtons { off, gr })
}

impl NativeSwitch {
    pub(crate) fn load(panel: &PluginPanel, lib: &PluginSpecLibrary, assets: &Assets) -> Option<Self> {
        Self::resolve(panel, |name| assets.images.get(&lib.sprite_key(name)?))
    }

    fn resolve(panel: &PluginPanel, image: impl Fn(&str) -> Option<Arc<ImageData>>) -> Option<Self> {
        let spec = &panel.spec;
        // Pultec-Pro powers individual sections. Raw and Ampeg already have host controls.
        // Moog Effect/Bypass leaves Drive/Gain and Output active. Only Power bypasses the whole plug-in.
        let (id, lamp_id) = match spec.effect_name.as_str() {
            "UAD UA 1176LN Legacy" | "UAD UA 1176SE Legacy" => ("filmstrip-12-meter-bank", None),
            "UAD UA 1176 Rev A" => ("meter_buttons-film", Some("power_led-film")),
            "UAD UA 1176AE" => ("meter_buttons-film", None),
            "UAD Moog Multimode Filter XL" => ("switch-24-power", None),
            "UAD Oxford Envolution" | "UAD Oxford Inflator" => ("power", None),
            "UAD Helios Type 69 Legacy" => ("switch-10-power", None),
            "UAD Neve 88RS" => ("switch-45-power", None),
            "UAD Neve 88RS Legacy" => ("switch-41-power", None),
            "UAD Pultec EQP-1A Legacy" => ("switch-10-power", Some("switch-11-power")),
            "UAD Teletronix LA-2" => ("power-slider", Some("power_light-film")),
            "UAD Teletronix LA-2A Gray" | "UAD Teletronix LA-2A Silver" => ("power-slider", None),
            "UAD Teletronix LA-2A Legacy" => ("switch-5-power", None),
            "UAD Moog Multimode Filter" | "UAD Moog Multimode Filter SE" => ("switch-19-power", None),
            _ => return None,
        };
        let find = |id: &str| {
            let mut matches = spec.elements.iter().enumerate().filter(|(_, e)| e.id == id);
            let found = matches.next()?;
            matches.next().is_none().then_some(found)
        };
        let (index, el) = find(id)?;
        let mut params = MockParams::from_spec(spec);
        // Oxford stores a bypass bit. Its zero state is powered.
        let inverted = id == "power";
        let (ordinal, buttons) = match id {
            "power" => {
                let (ordinal, labels) = match spec.effect_name.as_str() {
                    "UAD Oxford Inflator" => (7, ["OUT", "IN"]),
                    "UAD Oxford Envolution" => (30, ["IN", "Bypassed"]),
                    _ => return None,
                };
                if el.kind != Switch
                    || el.param != Some(ordinal)
                    || spec.parameter(ordinal)?.name != "Power Bypass"
                    || panel.step_labels(ordinal, &params) != labels
                {
                    return None;
                }
                (ordinal, None)
            }
            "filmstrip-12-meter-bank" | "meter_buttons-film" => {
                (5, Some(meter_buttons(panel, index, id == "filmstrip-12-meter-bank")?))
            }
            _ => {
                let ordinal = el.param?;
                if el.kind != Switch
                    || spec.parameter(ordinal)?.name != "Power"
                    || panel.steps(ordinal, &params) != 2
                    || panel.step_labels(ordinal, &params) != ["Off", "On"]
                {
                    return None;
                }
                (ordinal, None)
            }
        };
        if spec.parameters.iter().filter(|p| p.index == ordinal).count() != 1 {
            return None;
        }
        let mut layer = |i: usize| {
            let e = &spec.elements[i];
            let rect = e.rect();
            let count = if buttons.is_some() && i == index { 4 } else { 2 };
            if !matches!(e.kind, Switch | Filmstrip)
                || e.frame_count() != count
                || !(rect.x >= 0.
                    && rect.y >= 0.
                    && rect.w > 0.
                    && rect.h > 0.
                    && rect.max_x() <= spec.size.w
                    && rect.max_y() <= spec.size.h)
            {
                return None;
            }
            // Ask the renderer for both states, including reversed strips
            // and lamps whose frame source follows the power switch.
            let mut frames = [0; 2];
            for (state, frame) in frames.iter_mut().enumerate() {
                params.set(ordinal, (state ^ usize::from(inverted)) as f64);
                if panel.opacity(e, &params) != 1. {
                    return None;
                }
                *frame = panel.display_frame(i, &params).0;
            }
            if !matches!((count, frames), (2, [0, 1] | [1, 0]) | (4, [3, 0])) {
                return None;
            }
            let sprite = image(e.sprite.as_deref()?)?;
            if sprite.width as f32 != rect.w * 2.
                || sprite.height as f32 != rect.h * 2. * count as f32
                || !sprite.height.is_multiple_of(count)
            {
                return None;
            }
            let bytes = sprite.rgba.len() / count as usize;
            let top = &sprite.rgba[..bytes];
            let bottom = &sprite.rgba[sprite.rgba.len() - bytes..];
            // Ignore RGB differences hidden under fully transparent pixels.
            let differs =
                top.chunks_exact(4).zip(bottom.chunks_exact(4)).any(|(a, b)| a != b && (a[3] != 0 || b[3] != 0));
            if !differs || [top, bottom].iter().any(|cell| cell.chunks_exact(4).all(|p| p[3] == 0)) {
                return None;
            }
            let frames = frames.map(|index| Frame { index, height: sprite.height / count });
            Some(Layer { rect, sprite, frames })
        };
        let switch = layer(index)?;
        let lamp = match lamp_id {
            Some(id) => Some(layer(find(id)?.0)?),
            None => None,
        };
        Some(Self { ordinal, inverted, switch, lamp, buttons })
    }

    pub(crate) fn rect(&self) -> Rect {
        self.rect_for(true)
    }

    pub(crate) fn rect_for(&self, powered: bool) -> Rect {
        match &self.buttons {
            Some(buttons) if powered => buttons.off,
            Some(buttons) => buttons.gr,
            None => self.switch.rect,
        }
    }

    /// The host accepts a bypass value or -1 for a normal toggle.
    pub(crate) fn hit(&self, x: f32, y: f32) -> Option<f32> {
        match &self.buttons {
            Some(buttons) if buttons.off.contains(x, y) => Some(1.),
            Some(buttons) if buttons.gr.contains(x, y) => Some(0.),
            Some(_) => None,
            None => self.switch.rect.contains(x, y).then_some(-1.),
        }
    }

    /// Keep both layers off the flattened plate. Only the switch gets a hit.
    pub(crate) fn owns(&self, dst: Rect) -> bool {
        self.switch.rect == dst || self.lamp.as_ref().is_some_and(|lamp| lamp.rect == dst)
    }

    pub(crate) fn set(&self, params: &mut MockParams, powered: bool) {
        params.set(self.ordinal, u8::from(powered ^ self.inverted) as f64);
    }

    pub(crate) fn sprites(&self, powered: bool) -> impl Iterator<Item = Sprite> + '_ {
        std::iter::once(&self.switch).chain(&self.lamp).map(move |layer| {
            let frame = layer.frames[powered as usize];
            Sprite::new(layer.sprite.clone(), layer.rect, Some(frame))
        })
    }

    pub(crate) fn draw(&self, out: &mut Pixmap, powered: bool, scale: Transform) {
        for layer in std::iter::once(&self.switch).chain(&self.lamp) {
            let frame = layer.frames[powered as usize];
            blit(out, &layer.sprite, layer.rect, Some(frame), scale);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn fixture() -> crate::PluginSpec {
        serde_json::from_value(json!({
            "schema": 2, "effectName": "UAD Moog Multimode Filter", "namePattern": "test",
            "size": {"w": 3, "h": 1},
            "parameters": [{"index":19, "name":"Power", "steps":["Off","On"]},
                           {"index":18, "name":"Bypass", "steps":["Bypass","Effect"], "default":1.0}],
            "elements": [{"id":"switch-19-power", "kind":"switch", "param":19,
                          "x":0,"y":0,"w":1,"h":1,"frames":2,"sprite":"test"},
                         {"id":"switch-18-bypass", "kind":"switch", "param":18,
                          "x":2,"y":0,"w":1,"h":1,"frames":2,"reverse":true,"sprite":"test"}]
        }))
        .unwrap()
    }

    fn resolve(spec: crate::PluginSpec, colors: [u8; 2]) -> Option<NativeSwitch> {
        let panel = PluginPanel::with_sprites(Arc::new(spec), "test", |_| None);
        NativeSwitch::resolve(&panel, |_| {
            let rgba = colors.into_iter().flat_map(|c| [c, 0, 0, 255].repeat(4)).collect();
            Some(Arc::new(ImageData { width: 2, height: 4, rgba }))
        })
    }

    #[test]
    fn moog_power_alone_controls_host_bypass() {
        for name in ["UAD Moog Multimode Filter", "UAD Moog Multimode Filter SE"] {
            let mut spec = fixture();
            spec.effect_name = name.into();
            let mut params = MockParams::from_spec(&spec);
            let control = resolve(spec.clone(), [12, 34]).unwrap();
            assert_eq!(control.hit(0.5, 0.5), Some(-1.));
            assert_eq!(control.hit(2.5, 0.5), None);
            let mut out = Pixmap::new(2, 2).unwrap();
            for (on, red) in [(true, 34), (false, 12)] {
                control.set(&mut params, on);
                assert_eq!(params.normalized(19), Some(if on { 1. } else { 0. }));
                assert_eq!(params.normalized(18), Some(1.));
                control.draw(&mut out, on, Transform::from_scale(2., 2.));
                assert_eq!(out.data()[0], red);
            }
            spec.elements.remove(0);
            assert!(resolve(spec, [12, 34]).is_none());
        }
    }

    #[test]
    fn lamp_follows_power_without_becoming_a_second_hit() {
        let mut spec = fixture();
        spec.effect_name = "UAD Pultec EQP-1A Legacy".into();
        spec.elements.truncate(1);
        spec.elements[0].id = "switch-10-power".into();
        let mut lamp = spec.elements[0].clone();
        lamp.id = "switch-11-power".into();
        lamp.x = 2.;
        let lamp_rect = lamp.rect();
        spec.elements.push(lamp);
        let control = resolve(spec, [12, 34]).unwrap();
        assert_eq!(control.hit(0.5, 0.5), Some(-1.));
        assert_eq!(control.hit(2.5, 0.5), None);
        assert!(control.owns(lamp_rect));
        assert_ne!(control.rect(), lamp_rect);
        assert!(control.owns(control.rect()));
    }

    #[test]
    fn reject_ambiguous_or_unusable_states() {
        assert!(resolve(fixture(), [12, 12]).is_none());
        let mut spec = fixture();
        spec.elements.push(spec.elements[0].clone());
        assert!(resolve(spec, [12, 34]).is_none());
        let mut spec = fixture();
        spec.parameters[0].steps.as_mut().unwrap().reverse();
        assert!(resolve(spec, [12, 34]).is_none());
        for name in ["EQ Enable", "Comp/Limit", "EQP Power", "Meter"] {
            let mut spec = fixture();
            spec.parameters[0].name = name.into();
            assert!(resolve(spec, [12, 34]).is_none());
        }
    }

    fn meter_fixture(legacy: bool) -> crate::PluginSpec {
        let mut raw = json!({
            "schema": 2, "effectName": "UAD UA 1176AE", "namePattern": "test",
            "size":{"w":2,"h":4},
            "parameters":[{"index":5,"name":"Meter","steps":["OFF","+4","+8","GR"]}],
            "elements":[
                {"id":"meter_buttons-film","kind":"filmstrip","sprite":"bank","frames":4,
                 "x":0,"y":0,"w":1,"h":4,"reverse":true,"frameSource":{"type":"param","param":5}},
                {"id":"meter_off-button","kind":"zone","param":5,"x":0,"y":3,"w":1,"h":1,
                 "action":{"type":"set","param":5,"value":0}},
                {"id":"meter_gr-button","kind":"zone","param":5,"x":0,"y":0,"w":1,"h":1,
                 "action":{"type":"set","param":5,"value":1}}
            ]
        });
        if legacy {
            raw["effectName"] = json!("UAD UA 1176LN Legacy");
            let elements = &mut raw["elements"];
            elements[0]["id"] = json!("filmstrip-12-meter-bank");
            elements[0]["reverse"] = json!(false);
            elements[0]["frameSource"] = json!({"type":"table","params":[5],
                "table":[{"key":[0],"frame":3},{"key":[1],"frame":0}]});
            elements[1]["id"] = json!("zone-13-meter-bank");
            elements[2]["id"] = json!("zone-16-meter-bank");
        }
        serde_json::from_value(raw).unwrap()
    }

    fn meter(spec: crate::PluginSpec, colors: [u8; 4]) -> Option<NativeSwitch> {
        let panel = PluginPanel::with_sprites(Arc::new(spec), "test", |_| None);
        NativeSwitch::resolve(&panel, |id| {
            let rgba = colors.into_iter().flat_map(|c| [c, 0, 0, 255].repeat(16)).collect();
            (id == "bank").then(|| Arc::new(ImageData { width: 2, height: 32, rgba }))
        })
    }

    #[test]
    fn only_meter_off_and_gr_select_bypass() {
        for legacy in [true, false] {
            let control = meter(meter_fixture(legacy), [12, 34, 56, 78]).unwrap();
            assert!(control.owns(Rect::new(0., 0., 1., 4.)));
            for y in [1.5, 2.5] {
                assert_eq!(control.hit(0.5, y), None);
            }
            for (powered, y, red, bypass) in [(true, 3.5, 12, 1.), (false, 0.5, 78, 0.)] {
                assert_eq!(control.rect_for(powered).center(), (0.5, y));
                assert_eq!(control.hit(0.5, y), Some(bypass));
                let mut out = Pixmap::new(2, 8).unwrap();
                control.draw(&mut out, powered, Transform::from_scale(2., 2.));
                assert!(out.data().chunks_exact(4).all(|p| p[0] == red));
            }
        }
    }

    #[test]
    fn reject_meter_without_verified_actions_or_states() {
        let mut spec = meter_fixture(false);
        spec.elements[1].action.as_mut().unwrap().param = Some(6);
        assert!(meter(spec, [1, 2, 3, 4]).is_none());
        let mut spec = meter_fixture(true);
        spec.elements[2].action.as_mut().unwrap().value = Some(0.667);
        assert!(meter(spec, [1, 2, 3, 4]).is_none());
        assert!(meter(meter_fixture(false), [1, 2, 3, 1]).is_none());
    }
}
