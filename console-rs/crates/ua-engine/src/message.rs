//! Messages from the engine: `{"path":P,"data":V,"parameters":{…},"error":"…"}`.

use crate::value::{Json, Value};

#[derive(Clone, Debug, PartialEq, Default)]
pub struct Message {
    pub path: String,
    /// `None` when the message had no `data` key (errors); `Some(Json::Null)` when it was null.
    pub data: Option<Json>,
    pub parameters: Option<serde_json::Map<String, Json>>,
    pub error: Option<String>,
    /// Human reason for `error` (the open-apollo daemon's `detail`); absent from a UA engine's replies.
    pub detail: Option<String>,
}

// Json maps retain only the last occurrence of a key. On the rare panel
// reply, let serde check the original keys at both levels before accepting
// it. PendingPanel checks the values against the actual gesture.
#[cfg(all(feature = "local-socket", target_os = "linux"))]
fn exact_receipt_fields(frame: &[u8], data: Option<&Json>) -> bool {
    use serde::{Deserialize, de::IgnoredAny};

    #[derive(Deserialize)]
    #[allow(dead_code)]
    struct Parameters {
        func_id: IgnoredAny,
        if_panel: IgnoredAny,
        expected: IgnoredAny,
        until_ns: IgnoredAny,
        next_panel: Option<IgnoredAny>,
    }

    #[derive(Deserialize)]
    #[allow(dead_code)]
    struct Receipt<'a> {
        path: IgnoredAny,
        parameters: Parameters,
        #[serde(borrow)]
        data: Option<&'a serde_json::value::RawValue>,
        error: Option<IgnoredAny>,
    }

    let Ok(receipt) = serde_json::from_slice::<Receipt>(frame) else { return false };
    // JSON normally discards decimal precision, exponent spelling and
    // rounding. A level receipt must echo the canonical one-decimal target.
    if let Some(Json::Number(n)) = data {
        return n.as_f64().is_some_and(|db| {
            receipt.data.is_some_and(|raw| raw.get() == crate::PanelValue::Db(db).wire())
        });
    }
    true
}

impl Message {
    pub fn new(path: impl Into<String>, data: Option<Json>) -> Message {
        Message {
            path: path.into(),
            data,
            parameters: None,
            error: None,
            detail: None,
        }
    }

    /// From a decoded JSON object with a `path` (or `url`) string.
    pub fn from_json(json: Json) -> Option<Message> {
        let Json::Object(mut o) = json else {
            return None;
        };
        // The panel protocol has no aliases or optional error payloads. Do not
        // normalize a malformed receipt into an apparent success.
        if o.get("parameters").and_then(Json::as_object).is_some_and(|p| p.contains_key("if_panel"))
            && (o.len() != 3 || !o.get("path").is_some_and(Json::is_string)
                || !(o.contains_key("data") || o.get("error").is_some_and(Json::is_string)))
        {
            return None;
        }
        let path = match o.remove("path") {
            Some(Json::String(p)) => p,
            _ => match o.remove("url") {
                Some(Json::String(p)) => p,
                _ => return None,
            },
        };
        let parameters = match o.remove("parameters") {
            Some(Json::Object(p)) => Some(p),
            _ => None,
        };
        let error = match o.remove("error") {
            Some(Json::String(e)) => Some(e),
            _ => None,
        };
        let detail = match o.remove("detail") {
            Some(Json::String(d)) if !d.is_empty() => Some(d),
            _ => None,
        };
        Some(Message {
            path,
            data: o.remove("data"),
            parameters,
            error,
            detail,
        })
    }

    /// The error for display: the `detail` reason with the code in parentheses, else the bare code.
    pub fn error_text(&self) -> Option<String> {
        let code = self.error.as_deref()?;
        Some(match &self.detail {
            Some(d) => format!("{d} ({code})"),
            None => code.to_owned(),
        })
    }

    /// Decodes one frame. Non-JSON frames (e.g. a legacy text `set <path> <v>` push) are `None`.
    pub fn decode(frame: &[u8]) -> Option<Message> {
        let first = frame.iter().find(|&&b| b > 0x20)?;
        if *first != b'{' {
            return None;
        }
        let msg = Message::from_json(serde_json::from_slice(frame).ok()?)?;
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        if msg.is_panel_reply() && !exact_receipt_fields(frame, msg.data.as_ref()) {
            return None;
        }
        Some(msg)
    }

    pub(crate) fn has_func_id(&self) -> bool {
        self.parameters.as_ref().is_some_and(|p| p.contains_key("func_id"))
    }

    /// Correlation id echoed by the engine in `parameters.func_id` (a number, or a string on the
    /// open-apollo daemon).
    pub fn func_id(&self) -> Option<u64> {
        match self.parameters.as_ref()?.get("func_id")? {
            Json::Number(n) => n.as_u64().or_else(|| n.as_f64().map(|f| f as u64)),
            Json::String(s) => s.parse().ok(),
            _ => None,
        }
    }

    /// True for a `multi` envelope (sent after `subscribe mode=multi`).
    pub fn is_multi(&self) -> bool {
        self.path == "multi" && matches!(self.data, Some(Json::Array(_)))
    }

    /// Expands a `multi` envelope into its inner messages; any other message is returned as is.
    pub fn flattened(self) -> Vec<Message> {
        if self.path == "multi"
            && let Some(Json::Array(items)) = self.data
        {
            return items.into_iter().filter_map(Message::from_json).collect();
        }
        vec![self]
    }

    /// The pushed value, for `<property>/value` messages.
    pub fn value(&self) -> Option<Value> {
        self.data.as_ref().map(Value::from_json)
    }

    pub(crate) fn is_panel_reply(&self) -> bool {
        self.parameters.as_ref().is_some_and(|p| p.contains_key("if_panel") || p.contains_key("until_ns") || p.contains_key("next_panel"))
            || matches!(self.error.as_deref(), Some("openapollo.panel_declined" | "openapollo.panel_unknown" | "openapollo.panel_changed"))
    }

    pub(crate) fn is_guarded_reply(&self) -> bool {
        self.is_panel_reply()
            || self.parameters.as_ref().is_some_and(|p| p.contains_key("if_plugin") || p.contains_key("if_chain"))
    }

    /// Guarded SET replies echo the request, which can differ from a
    /// push. An ordinary engine's value echo retains its legacy semantics.
    pub fn is_value_push(&self) -> bool {
        self.error.is_none()
            && self.data.is_some()
            && self.path.ends_with("/value")
            && !self.is_guarded_reply()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(all(feature = "local-socket", target_os = "linux"))]
    #[test]
    fn rejects_duplicate_receipt_fields_including_escaped_keys() {
        let wire = r#"{"path":"/Mute/value","parameters":{"func_id":1,"if_panel":"n","expected":"false","until_ns":"1"},"data":true}"#;
        assert!(Message::decode(wire.as_bytes()).is_some());
        for malformed in [
            wire.replace(r#""data""#, r#""d\u0061ta":false,"data""#),
            wire.replace(r#""func_id""#, r#""func_id":2,"func_id""#),
            wire.replace(r#""parameters""#, r#""parameters":{},"parameters""#),
        ] {
            assert!(Message::decode(malformed.as_bytes()).is_none());
        }
    }

    #[test]
    fn error_text_prefers_the_daemon_detail_and_keeps_the_code() {
        let frame = br#"{"path":"/devices/1/inputs/0/effects/0/EffectName/value",
            "error":"openapollo.plugin_transaction_failed",
            "detail":"This driver does not support stereo native chains"}"#;
        let m = Message::decode(frame).unwrap();
        assert_eq!(
            m.error_text().as_deref(),
            Some("This driver does not support stereo native chains (openapollo.plugin_transaction_failed)")
        );
        let bare = Message::decode(br#"{"path":"/SampleRate","error":"Unable to set value."}"#).unwrap();
        assert_eq!(bare.error_text().as_deref(), Some("Unable to set value."));
        assert_eq!(Message::decode(br#"{"path":"/x","data":1}"#).unwrap().error_text(), None);
    }
}
