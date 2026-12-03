//! The reasoning effort of the run's models.
//!
//! OpenCode has no effort option of its own. Each model of its registry has `variants`: named
//! sets of provider options, such as `{"reasoningEffort": "high"}` for an OpenAI-compatible
//! provider or `{"reasoning": {"effort": "high"}}` for OpenRouter. The run picks the variant of
//! its effort for each model and writes the options of that variant into the model options of
//! the project config. OpenCode sends the model options with every request of the model: the
//! main agent, the sub-agents, and the session after a compaction or a resume.

use serde_json::{Map, Value};
use tracing::{info, warn};

/// The variant names of OpenCode that are effort levels, from low to high. `none` turns
/// reasoning off.
const VARIANT_LEVELS: [&str; 7] = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];

/// The effort of one model of the run: the variant that OpenCode sends for it.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct ModelEffort {
    /// The provider of the model, as in `provider/model`.
    pub provider: String,
    /// The model id within the provider.
    pub model_id: String,
    /// The name of the variant.
    pub variant: String,
    /// The provider options of the variant.
    pub options: Map<String, Value>,
}

/// The effort `level` of `model` (`provider/model`), from the `variants` of its registry
/// entry. `None`, with a warning, when the model has no variant for an effort level: the run
/// then sends no effort for it.
pub(crate) fn model_effort(model: &str, entry: &Value, level: &str) -> Option<ModelEffort> {
    let (provider, model_id) = model.split_once('/')?;
    let variants = entry.get("variants").and_then(Value::as_object);
    let Some((variant, options)) = variants.and_then(|variants| pick_variant(variants, level))
    else {
        let names: Vec<&str> = variants
            .into_iter()
            .flatten()
            .map(|(name, _)| name.as_str())
            .collect();
        let names = if names.is_empty() {
            "none".to_owned()
        } else {
            names.join(", ")
        };
        warn!(
            "OpenCode model {model} has no reasoning variant (variants: {names}): the effort \
             {level} is not applied to it"
        );
        return None;
    };
    let payload = Value::Object(options.clone());
    info!("OpenCode effort of {model}: {level} -> variant {variant}, options {payload}");
    Some(ModelEffort {
        provider: provider.to_owned(),
        model_id: model_id.to_owned(),
        variant: variant.to_owned(),
        options: options.clone(),
    })
}

/// The variant for the effort `level`: the variant of that name, else the nearest higher
/// level, else the nearest lower one. `none` only when `level` is `none`. Variants with other
/// names are not effort levels and are not picked.
fn pick_variant<'v>(
    variants: &'v Map<String, Value>,
    level: &str,
) -> Option<(&'v str, &'v Map<String, Value>)> {
    let rank_of = |name: &str| VARIANT_LEVELS.iter().position(|level| *level == name);
    let wanted = rank_of(level)?;
    let candidates = variants.iter().filter_map(|(name, options)| {
        let rank = rank_of(name).filter(|&rank| name != "none" || rank == wanted)?;
        Some((rank, name.as_str(), options.as_object()?))
    });
    // Exact first, then higher by distance, then lower by distance.
    let (_, name, options) = candidates.min_by_key(|&(rank, _, _)| {
        if rank >= wanted {
            (0, rank - wanted)
        } else {
            (1, wanted - rank)
        }
    })?;
    Some((name, options))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// The variant name that `pick_variant` picks for `level`.
    fn picked(variants: Value, level: &str) -> Option<String> {
        let variants = variants.as_object().unwrap().clone();
        pick_variant(&variants, level).map(|(name, _)| name.to_owned())
    }

    #[test]
    fn the_exact_level_else_the_nearest_higher_else_the_nearest_lower() {
        let effort = |level| json!({ "reasoningEffort": level });
        let deepseek = json!({"low": effort("low"), "high": effort("high"), "max": effort("max")});
        assert_eq!(picked(deepseek.clone(), "low").as_deref(), Some("low"));
        assert_eq!(picked(deepseek.clone(), "medium").as_deref(), Some("high"));
        assert_eq!(picked(deepseek.clone(), "xhigh").as_deref(), Some("max"));
        let qwen = json!({"none": {}, "low": {}, "medium": {}, "xhigh": {}});
        assert_eq!(picked(qwen.clone(), "high").as_deref(), Some("xhigh"));
        assert_eq!(picked(qwen.clone(), "max").as_deref(), Some("xhigh"));
        // `none` turns reasoning off: only when asked for.
        assert_eq!(picked(json!({"none": {}}), "low"), None);
        assert_eq!(picked(json!({"none": {}}), "none").as_deref(), Some("none"));
        // A name that is not an effort level.
        assert_eq!(picked(json!({"thinking": {}}), "medium"), None);
    }

    #[test]
    fn a_model_without_variants_gets_no_effort() {
        let entry = json!({"id": "m", "providerID": "p", "variants": {}});
        assert_eq!(model_effort("p/m", &entry, "medium"), None);
        assert_eq!(model_effort("p/m", &json!({"id": "m"}), "medium"), None);
        let entry = json!({"variants": {"high": {"reasoning": {"effort": "high"}}}});
        let effort = model_effort("openrouter/deepseek/v4", &entry, "medium").unwrap();
        assert_eq!(
            (effort.provider.as_str(), effort.model_id.as_str()),
            ("openrouter", "deepseek/v4")
        );
        assert_eq!(effort.variant, "high");
        assert_eq!(
            Value::Object(effort.options),
            json!({"reasoning": {"effort": "high"}})
        );
    }
}
