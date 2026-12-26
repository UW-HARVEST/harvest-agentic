//! The part of a translated crate's `.cargo/config.toml` that belongs to the result.
//!
//! The code of a crate can depend on codegen options (for example `force-frame-pointers`), so
//! these options stay with the crate. Everything else in the file configures the build machine
//! (linker, wrappers, environment, registries) or can loosen the checks on the crate, and is
//! dropped. The filter is an allowlist: what it does not know, it drops.

use std::fs;
use std::io;
use std::path::Path;
use toml_edit::{Array, DocumentMut, Item, Table, TableLike, value};
use tracing::warn;

/// Path of the Cargo configuration file, relative to the crate.
pub const CARGO_CONFIG_PATH: &str = ".cargo/config.toml";

/// Reads the `.cargo/config.toml` of `crate_dir` and returns the content to keep: only the
/// codegen options (`-C`, `--codegen`) in `rustflags` of `[build]` and `[target.<name>]`, without
/// the linker options. Returns the bytes of the file unchanged when there is nothing to drop, and
/// `None` when there is nothing to keep. Logs what it drops. Does not follow symbolic links.
pub fn codegen_flags_config(crate_dir: &Path) -> Option<Vec<u8>> {
    let path = crate_dir.join(CARGO_CONFIG_PATH);
    if !fs::symlink_metadata(path.parent()?).is_ok_and(|m| m.is_dir())
        || !fs::symlink_metadata(&path).is_ok_and(|m| m.is_file())
    {
        return None;
    }
    let parsed = fs::read_to_string(&path).and_then(|text| {
        let doc: DocumentMut = text.parse().map_err(io::Error::other)?;
        Ok((text, doc))
    });
    let (text, doc) = match parsed {
        Ok(parsed) => parsed,
        Err(e) => {
            warn!("Dropped {}: {e}", path.display());
            return None;
        }
    };
    let (kept, dropped) = filter(&doc);
    if !dropped.is_empty() {
        warn!("Dropped from {}: {}", path.display(), dropped.join(", "));
    }
    if kept.is_empty() {
        None
    } else if dropped.is_empty() {
        Some(text.into_bytes())
    } else {
        Some(kept.to_string().into_bytes())
    }
}

/// Splits a Cargo configuration into the part to keep and the names of what is dropped.
fn filter(config: &DocumentMut) -> (DocumentMut, Vec<String>) {
    let mut kept = DocumentMut::new();
    let mut dropped = Vec::new();
    for (key, item) in config.iter() {
        match (key, item.as_table_like()) {
            ("build", Some(build)) => {
                if let Some(table) = filter_table(build, key, &mut dropped) {
                    kept.insert(key, Item::Table(table));
                }
            }
            ("target", Some(targets)) => {
                let mut kept_targets = Table::new();
                kept_targets.set_implicit(true);
                for (name, target) in targets.iter() {
                    let path = format!("target.{name}");
                    match target.as_table_like() {
                        Some(target) => {
                            if let Some(table) = filter_table(target, &path, &mut dropped) {
                                kept_targets.insert(name, Item::Table(table));
                            }
                        }
                        None => dropped.push(path),
                    }
                }
                if !kept_targets.is_empty() {
                    kept.insert(key, Item::Table(kept_targets));
                }
            }
            _ => dropped.push(key.to_owned()),
        }
    }
    (kept, dropped)
}

/// Keeps the codegen options of `rustflags` in a `[build]` or `[target.<name>]` table. `None`
/// when there are none.
fn filter_table(table: &dyn TableLike, path: &str, dropped: &mut Vec<String>) -> Option<Table> {
    let mut kept = Array::new();
    for (key, item) in table.iter() {
        let flags = if key == "rustflags" {
            rustflags(item)
        } else {
            None
        };
        let Some(flags) = flags else {
            dropped.push(format!("{path}.{key}"));
            continue;
        };
        let mut flags = flags.into_iter().peekable();
        while let Some(flag) = flags.next() {
            // The option is the next element, or it is joined to the flag.
            let (option, next) = if flag == "-C" || flag == "--codegen" {
                let next = flags.next();
                (next.clone(), next)
            } else {
                let joined = flag
                    .strip_prefix("--codegen=")
                    .or_else(|| flag.strip_prefix("-C"));
                (joined.map(str::to_owned), None)
            };
            if option.is_some_and(|option| is_kept_option(&option)) {
                kept.push(flag);
                kept.extend(next);
            } else {
                let next = next.map(|next| format!(" {next}")).unwrap_or_default();
                dropped.push(format!("{path}.{key} {flag}{next}"));
            }
        }
    }
    if kept.is_empty() {
        return None;
    }
    let mut table = Table::new();
    table.insert("rustflags", value(kept));
    Some(table)
}

/// The flags of a `rustflags` value: an array of strings, or a string separated by spaces.
fn rustflags(item: &Item) -> Option<Vec<String>> {
    if let Some(flags) = item.as_str() {
        return Some(flags.split_whitespace().map(str::to_owned).collect());
    }
    item.as_array()?
        .iter()
        .map(|flag| flag.as_str().map(str::to_owned))
        .collect()
}

/// Whether `option` (`name[=value]`) is a codegen option that does not concern the linker.
fn is_kept_option(option: &str) -> bool {
    let name = option.split_once('=').map_or(option, |(name, _)| name);
    !name.is_empty()
        && !name.starts_with("link")
        && name
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
}

#[cfg(all(not(miri), test))]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;

    /// What stays of a `.cargo/config.toml` with this content.
    fn keep(content: &str) -> Option<String> {
        let dir = tempfile::tempdir().unwrap();
        fs::create_dir(dir.path().join(".cargo")).unwrap();
        fs::write(dir.path().join(CARGO_CONFIG_PATH), content).unwrap();
        codegen_flags_config(dir.path()).map(|bytes| String::from_utf8(bytes).unwrap())
    }

    #[test]
    fn codegen_flags_stay_byte_for_byte() {
        for content in [
            "# why\n[build]\nrustflags = [ \"-C\",\"force-frame-pointers=yes\" ]\n",
            "build.rustflags = '-Ctarget-cpu=x86-64-v3  --codegen opt-level=2'\n",
            "[target.'cfg(unix)']\nrustflags = [\"--codegen=panic=abort\", \"-C\", \"no-redzone\"]",
        ] {
            assert_eq!(keep(content).as_deref(), Some(content));
        }
    }

    #[test]
    fn other_flags_and_keys_are_dropped() {
        let kept = keep(
            r#"
include = ["other.toml"]
[env]
RUSTC_BOOTSTRAP = "1"
[build]
jobs = 1
rustc-wrapper = "tools/wrap"
rustflags = ["-Zunstable-options", "-C", "force-frame-pointers=yes", "-A", "warnings",
             "--cfg", "x", "-C", "linker=tools/cc", "-L", "lib", "-Copt-level=2"]
[target.x86_64-unknown-linux-gnu]
linker = "tools/cc"
rustflags = "-lfoo -C target-cpu=native -Clink-arg=-s"
[target.'cfg(windows)']
runner = "wine"
"#,
        );
        assert_eq!(
            kept.as_deref(),
            Some(
                r#"[build]
rustflags = ["-C", "force-frame-pointers=yes", "-Copt-level=2"]

[target.x86_64-unknown-linux-gnu]
rustflags = ["-C", "target-cpu=native"]
"#
            )
        );
    }

    #[test]
    fn nothing_stays_without_codegen_flags() {
        for content in [
            "",
            "[env]\nRUSTC_BOOTSTRAP = \"1\"\n",
            "[build]\nrustflags = []\n",
            "[build]\nrustflags = [\"-C\"]\n",
            "[build]\nrustflags = [\"-C\", 1]\n",
            "[build]\nrustflags = [\"-C opt-level=2\"]\n",
            "[build]\nrustflags = \"--cfg x -C link-arg=-s --codegen=linker-flavor=ld\"\n",
            "[target]\nx86_64-unknown-linux-gnu = 1\n",
            "[profile.release]\nopt-level = 2\n",
            "[build\nrustflags = \"-Copt-level=2\"",
        ] {
            assert_eq!(keep(content), None, "{content}");
        }
    }

    #[test]
    fn symlinks_are_not_followed() {
        let real = tempfile::tempdir().unwrap();
        let config = real.path().join("config.toml");
        fs::write(&config, "[build]\nrustflags = \"-Copt-level=2\"\n").unwrap();

        let dir = tempfile::tempdir().unwrap();
        assert_eq!(codegen_flags_config(dir.path()), None);
        symlink(real.path(), dir.path().join(".cargo")).unwrap();
        assert_eq!(codegen_flags_config(dir.path()), None);

        let dir = tempfile::tempdir().unwrap();
        fs::create_dir(dir.path().join(".cargo")).unwrap();
        symlink(&config, dir.path().join(CARGO_CONFIG_PATH)).unwrap();
        assert_eq!(codegen_flags_config(dir.path()), None);
    }
}
