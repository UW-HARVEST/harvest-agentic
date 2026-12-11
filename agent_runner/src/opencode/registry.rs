//! Model limits and reasoning variants from the OpenCode model registry
//! (`opencode models --verbose`).

use std::process::Command;
use tracing::{info, warn};

use super::effort::{ModelEffort, model_effort};
use crate::AgentInvocation;
use crate::prompt::{ModelLimits, RegistryLimits};

/// The registry limits of the run's models, and the effort of the run for each model (see
/// `effort`): one lookup per model, read once per stage. A model left to the CLI default has no
/// entry, and no effort.
pub(crate) fn load_registry(
    invocation: &AgentInvocation<'_>,
) -> Result<(RegistryLimits, Vec<ModelEffort>), Box<dyn std::error::Error>> {
    let mut efforts = Vec::new();
    let mut load = |model: &str| -> Result<ModelLimits, Box<dyn std::error::Error>> {
        let (limits, entry) = load_opencode_model(model, run_opencode_models)?;
        efforts.extend(model_effort(model, &entry, invocation.effort));
        Ok(limits)
    };
    if invocation.model.is_none() {
        warn!(
            "OpenCode runs on the model of its configuration: the effort {} is not applied to it",
            invocation.effort
        );
    }
    let main = invocation.model.map(&mut load).transpose()?;
    let subagent = invocation.subagent_model.map(&mut load).transpose()?;
    Ok((RegistryLimits { main, subagent }, efforts))
}

/// OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX (opencode#29363 workaround).
/// OpenCode caps each model at `min(limit.output, cap)`, and a model with
/// no output limit at the cap itself. So the cap is the larger limit, set
/// only when every model has one; else `None` keeps the 32k default.
pub(crate) fn output_cap(limits: &RegistryLimits) -> Option<u64> {
    let main = limits.main.as_ref()?.output?;
    match &limits.subagent {
        None => Some(main),
        Some(subagent) => Some(main.max(subagent.output?)),
    }
}

/// The limits of `model` and its registry entry.
fn load_opencode_model(
    model: &str,
    list_models: impl Fn(Option<&str>) -> Result<String, Box<dyn std::error::Error>>,
) -> Result<(ModelLimits, serde_json::Value), Box<dyn std::error::Error>> {
    let (provider, id) = parse_opencode_model(model)?;
    let mut resolved = None;
    for (listing, filter) in [("provider", Some(provider.as_str())), ("global", None)] {
        let output = match list_models(filter) {
            Ok(output) => output,
            Err(_) if resolved.is_some() => break,
            Err(error) => return Err(error),
        };
        if let Some(entry) = extract_model_from_output(&output, &provider, &id) {
            resolved = Some((entry, listing, id.as_str()));
            break;
        }
        // Some registry IDs include a suffix such as `:free`. Use the base ID only
        // as a fallback for routing hints such as `:floor` without their own entry.
        if resolved.is_none()
            && let Some((base_id, _)) = id.split_once(':')
        {
            resolved = extract_model_from_output(&output, &provider, base_id)
                .map(|entry| (entry, listing, base_id));
        }
    }

    let (entry, listing, metadata_id) = resolved.ok_or_else(|| format!(
        "OpenCode model metadata not found for {model}; run `opencode models --verbose` and verify the model exists with a limit.context field"
    ))?;
    info!(
        "Resolved OpenCode model limits from {listing} listing (provider={provider}, id={metadata_id}): context={}, output={:?}",
        entry.0.context, entry.0.output,
    );
    Ok(entry)
}

pub(super) fn parse_opencode_model(
    model: &str,
) -> Result<(String, String), Box<dyn std::error::Error>> {
    match model.split_once('/') {
        Some((provider, id)) if !provider.is_empty() && !id.is_empty() => {
            Ok((provider.to_string(), id.to_string()))
        }
        _ => Err(format!("OpenCode model must be in provider/model format, got: {model}").into()),
    }
}

pub(super) fn run_opencode_models(
    provider: Option<&str>,
) -> Result<String, Box<dyn std::error::Error>> {
    let mut cmd = Command::new("opencode");
    cmd.arg("models");
    if let Some(provider) = provider {
        cmd.arg(provider);
    }
    cmd.arg("--verbose");
    let output = cmd.output()?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!(
            "opencode models --verbose failed (status={}): {}",
            output.status,
            stderr.trim()
        )
        .into());
    }
    Ok(String::from_utf8_lossy(&output.stdout).into_owned())
}

/// The limits and the entry of the model `expected_provider`/`expected_id` in the output of
/// `opencode models --verbose`.
fn extract_model_from_output(
    output: &str,
    expected_provider: &str,
    expected_id: &str,
) -> Option<(ModelLimits, serde_json::Value)> {
    let mut buf: Vec<String> = Vec::new();
    let mut collecting = false;
    let mut brace_depth: i32 = 0;

    for raw_line in output.lines() {
        let trimmed = raw_line.trim();
        if !collecting {
            if trimmed.starts_with('{') {
                buf.clear();
                buf.push(trimmed.to_string());
                collecting = true;
                brace_depth = trimmed.chars().filter(|&c| c == '{').count() as i32
                    - trimmed.chars().filter(|&c| c == '}').count() as i32;
                if brace_depth <= 0 {
                    // Single-line JSON object
                    collecting = false;
                    if let Ok(value) = serde_json::from_str::<serde_json::Value>(trimmed) {
                        let provider = value
                            .get("providerID")
                            .and_then(|v| v.as_str())
                            .unwrap_or("");
                        let id = value.get("id").and_then(|v| v.as_str()).unwrap_or("");
                        if provider == expected_provider && id == expected_id {
                            let Some(limit) = value.get("limit") else {
                                continue;
                            };
                            let Some(context) = limit.get("context").and_then(|v| v.as_u64())
                            else {
                                continue;
                            };
                            let output = registry_output_limit(limit);
                            return Some((ModelLimits { context, output }, value));
                        }
                    }
                }
            }
            continue;
        }

        buf.push(trimmed.to_string());
        brace_depth += trimmed.chars().filter(|&c| c == '{').count() as i32
            - trimmed.chars().filter(|&c| c == '}').count() as i32;
        if brace_depth > 0 {
            continue;
        }

        let joined = buf.join("\n");
        collecting = false;
        buf.clear();

        let value = match serde_json::from_str::<serde_json::Value>(&joined) {
            Ok(v) => v,
            Err(_) => continue,
        };
        let provider = value
            .get("providerID")
            .and_then(|v| v.as_str())
            .unwrap_or("");
        let id = value.get("id").and_then(|v| v.as_str()).unwrap_or("");
        if provider == expected_provider && id == expected_id {
            let Some(limit) = value.get("limit") else {
                continue;
            };
            let Some(context) = limit.get("context").and_then(|v| v.as_u64()) else {
                continue;
            };
            let output = registry_output_limit(limit);
            return Some((ModelLimits { context, output }, value));
        }
    }

    None
}

/// The `limit.output` of a registry entry. OpenCode stores a missing output
/// limit as 0, so 0 means none.
fn registry_output_limit(limit: &serde_json::Value) -> Option<u64> {
    limit
        .get("output")
        .and_then(|v| v.as_u64())
        .filter(|&output| output > 0)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn limits(context: u64, output: Option<u64>) -> ModelLimits {
        ModelLimits { context, output }
    }

    fn extract_model_limits_from_output(
        output: &str,
        provider: &str,
        id: &str,
    ) -> Option<ModelLimits> {
        extract_model_from_output(output, provider, id).map(|(limits, _)| limits)
    }

    #[test]
    fn output_cap_needs_the_output_limit_of_every_model() {
        let cap = |main, subagent| output_cap(&RegistryLimits { main, subagent });
        assert_eq!(cap(Some(limits(1, Some(128_000))), None), Some(128_000));
        // The larger limit; OpenCode's min() keeps each model at its own.
        assert_eq!(
            cap(Some(limits(1, Some(32_000))), Some(limits(1, Some(65_536)))),
            Some(65_536)
        );
        // A model without an output limit would get the cap itself.
        assert_eq!(
            cap(Some(limits(1, Some(65_536))), Some(limits(1, None))),
            None
        );
        assert_eq!(
            cap(Some(limits(1, None)), Some(limits(1, Some(65_536)))),
            None
        );
        // The main model left to the CLI default has no registry entry.
        assert_eq!(cap(None, Some(limits(1, Some(65_536)))), None);
        assert_eq!(cap(None, None), None);
    }

    #[test]
    fn extract_model_limits_matches_provider_and_id() {
        let sample = concat!(
            "opencode-go/mimo-v2.5-pro\n",
            "{\n",
            "  \"id\": \"mimo-v2.5-pro\",\n",
            "  \"providerID\": \"opencode-go\",\n",
            "  \"name\": \"MiMo V2.5 Pro\",\n",
            "  \"limit\": {\n",
            "    \"context\": 1048576,\n",
            "    \"output\": 128000\n",
            "  }\n",
            "}\n",
        );
        let limits = extract_model_limits_from_output(sample, "opencode-go", "mimo-v2.5-pro")
            .expect("limits must be found");
        assert_eq!(limits.context, 1_048_576);
        assert_eq!(limits.output, Some(128_000));
    }

    #[test]
    fn extract_model_limits_requires_exact_match() {
        let sample = concat!(
            "opencode-go/mimo-v2.5-pro\n",
            "{\n",
            "  \"id\": \"mimo-v2.5-pro\",\n",
            "  \"providerID\": \"opencode-go\",\n",
            "  \"limit\": {\n",
            "    \"context\": 1048576,\n",
            "    \"output\": 128000\n",
            "  }\n",
            "}\n",
        );
        assert!(extract_model_limits_from_output(sample, "opencode-go", "mimo-v2.5").is_none());
        assert!(
            extract_model_limits_from_output(sample, "other-provider", "mimo-v2.5-pro").is_none()
        );
    }

    #[test]
    fn registry_prefers_the_full_model_id_over_a_base_id() {
        let base =
            r#"{"id":"meta/muse-ember-1.1","providerID":"openrouter","limit":{"context":8192}}"#;
        let free = r#"{"id":"meta/muse-ember-1.1:free","providerID":"openrouter","limit":{"context":1048576,"output":524288}}"#;
        let (actual, _) = load_opencode_model("openrouter/meta/muse-ember-1.1:free", |filter| {
            Ok(match filter {
                Some("openrouter") => base.to_owned(),
                None => free.to_owned(),
                Some(other) => panic!("unexpected provider: {other}"),
            })
        })
        .unwrap();
        assert_eq!(actual, limits(1_048_576, Some(524_288)));
    }

    #[test]
    fn registry_falls_back_to_the_base_id_for_a_routing_hint() {
        let base = r#"{"id":"meta/muse-ember","providerID":"openrouter","limit":{"context":8192}}"#;
        let (actual, _) = load_opencode_model("openrouter/meta/muse-ember:floor", |filter| {
            Ok(if filter == Some("openrouter") {
                base
            } else {
                ""
            }
            .to_owned())
        })
        .unwrap();
        assert_eq!(actual, limits(8192, None));
    }

    #[test]
    fn registry_output_limit_zero_means_none() {
        let sample = r#"{"id": "m", "providerID": "p", "limit": {"context": 8192, "output": 0}}"#;
        assert_eq!(
            extract_model_limits_from_output(sample, "p", "m"),
            Some(limits(8192, None))
        );
    }
}
