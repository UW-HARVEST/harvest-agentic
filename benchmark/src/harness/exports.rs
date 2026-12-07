//! The exported symbols of the translated artifacts against those of the C reference: a report
//! next to the test results. It changes no test result and no score.
//!
//! The C side is the C source that the snapshot carries (`.harvest/c_src`, what the translation
//! was given), built by the `harvest-bench` runner as it builds every reference: with the build
//! files of the C source and their default settings. The symbols of an artifact come from the
//! runner's [`exported_symbols`], the same rule for C and Rust.
//!
//! An artifact is compared when the program declares it: the shared library always, the
//! executable only when the C executable or the Rust executable exports a symbol.

use harvest_bench::{build_c_reference, exported_symbols, Artifacts, Dimension, ProgramSpec};
use harvest_core::stage_manifest;
use serde::Serialize;
use std::collections::BTreeSet;
use std::path::Path;
use std::time::Instant;

/// Where the C reference is built, relative to the snapshot directory.
const C_REFERENCE_BUILD_SUBDIR: &str = "target/c_reference_build";

/// The report file, in the snapshot's `.harvest/`.
pub const EXPORTS_FILE: &str = "exports.json";

/// The comparison of one artifact.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct ArtifactComparison {
    /// `lib` or `bin`.
    pub artifact: Dimension,
    /// File name of the C artifact.
    pub c_file: String,
    /// File name of the Rust artifact. Absent when the crate did not build it: then every C
    /// symbol is missing.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub rust_file: Option<String>,
    pub c_exports: usize,
    pub rust_exports: usize,
    /// Symbols that the C artifact exports and the Rust artifact does not.
    pub missing: Vec<String>,
    /// Symbols that the Rust artifact exports and the C artifact does not.
    pub extra: Vec<String>,
}

impl ArtifactComparison {
    fn new(
        artifact: Dimension,
        c_file: String,
        rust_file: Option<String>,
        c: &[String],
        rust: &[String],
    ) -> Self {
        let c_set: BTreeSet<&String> = c.iter().collect();
        let rust_set: BTreeSet<&String> = rust.iter().collect();
        ArtifactComparison {
            artifact,
            c_file,
            rust_file,
            c_exports: c_set.len(),
            rust_exports: rust_set.len(),
            missing: c_set.difference(&rust_set).map(|s| (*s).clone()).collect(),
            extra: rust_set.difference(&c_set).map(|s| (*s).clone()).collect(),
        }
    }
}

/// The report of one program: what [`EXPORTS_FILE`] holds.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct ExportReport {
    pub artifacts: Vec<ArtifactComparison>,
}

/// The counts of one artifact: its columns of `results.csv`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct ExportCounts {
    pub c_exports: usize,
    pub rust_exports: usize,
    pub missing_exports: usize,
    pub extra_exports: usize,
}

/// The counts of a program, for each artifact that was compared.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize)]
pub struct ProgramExports {
    pub lib: Option<ExportCounts>,
    pub bin: Option<ExportCounts>,
}

impl ExportReport {
    pub fn counts(&self) -> ProgramExports {
        let of = |dim| {
            let a = self.artifacts.iter().find(|a| a.artifact == dim)?;
            Some(ExportCounts {
                c_exports: a.c_exports,
                rust_exports: a.rust_exports,
                missing_exports: a.missing.len(),
                extra_exports: a.extra.len(),
            })
        };
        ProgramExports {
            lib: of(Dimension::Lib),
            bin: of(Dimension::Bin),
        }
    }
}

fn file_name(path: &Path) -> String {
    path.file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .into_owned()
}

/// Builds the C reference of the snapshot and compares each artifact that counts.
fn compare(
    program_dir: &Path,
    c_src: &Path,
    program: &ProgramSpec,
    rust: &Artifacts,
) -> harvest_bench::Result<ExportReport> {
    let c = build_c_reference(c_src, &program_dir.join(C_REFERENCE_BUILD_SUBDIR), program)?;
    let mut artifacts = Vec::new();
    for dim in [Dimension::Lib, Dimension::Bin] {
        let Some(c_path) = c.get(dim) else { continue };
        let c_symbols = exported_symbols(c_path)?;
        let rust_path = rust.get(dim);
        let rust_symbols = match rust_path {
            Some(path) => exported_symbols(path)?,
            None => Vec::new(),
        };
        if dim == Dimension::Bin && c_symbols.is_empty() && rust_symbols.is_empty() {
            continue;
        }
        artifacts.push(ArtifactComparison::new(
            dim,
            file_name(c_path),
            rust_path.map(|path| file_name(path)),
            &c_symbols,
            &rust_symbols,
        ));
    }
    Ok(ExportReport { artifacts })
}

/// Removes the report that an earlier grading left in the snapshot, so that a grading that
/// measures nothing (the crate does not build, the C build fails) leaves no report of another
/// state of the crate.
pub fn remove_report(program_dir: &Path) {
    let file = stage_manifest::meta_dir(program_dir).join(EXPORTS_FILE);
    if let Err(e) = std::fs::remove_file(&file) {
        if e.kind() != std::io::ErrorKind::NotFound {
            log::warn!("Exported symbols: could not remove {}: {e}", file.display());
        }
    }
}

/// Measures the exported symbols of a graded snapshot: `rust` are the artifacts that the crate
/// built, `program` is the declaration of the suite. Writes [`EXPORTS_FILE`] and returns the
/// counts. They are empty when the snapshot carries no C source or the measurement fails:
/// grading goes on without them.
pub fn measure(program_dir: &Path, program: &ProgramSpec, rust: &Artifacts) -> ProgramExports {
    let c_src = stage_manifest::c_source_dir(program_dir);
    if !c_src.join("CMakeLists.txt").is_file() {
        log::info!("Exported symbols: not measured (the snapshot carries no C source)");
        return ProgramExports::default();
    }
    let start = Instant::now();
    let report = match compare(program_dir, &c_src, program, rust) {
        Ok(report) => report,
        Err(e) => {
            log::warn!("Exported symbols: not measured: {e}");
            return ProgramExports::default();
        }
    };
    let file = stage_manifest::meta_dir(program_dir).join(EXPORTS_FILE);
    let written = serde_json::to_string_pretty(&report)
        .map_err(std::io::Error::from)
        .and_then(|text| std::fs::write(&file, text));
    if let Err(e) = written {
        log::warn!("Exported symbols: could not write {}: {e}", file.display());
    }
    for a in &report.artifacts {
        log::info!(
            "Exported symbols ({}): C {}, Rust {}, missing {}, extra {}",
            a.artifact,
            a.c_exports,
            a.rust_exports,
            a.missing.len(),
            a.extra.len()
        );
    }
    log::info!(
        "Exported symbols: measured in {:.1} s, lists in {}",
        start.elapsed().as_secs_f64(),
        file.display()
    );
    report.counts()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn names(list: &[&str]) -> Vec<String> {
        list.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn an_artifact_lists_the_symbols_of_one_side_only() {
        let lib = ArtifactComparison::new(
            Dimension::Lib,
            "libx.so".to_owned(),
            Some("libx.so".to_owned()),
            &names(&["a", "b", "c"]),
            &names(&["b", "c", "d", "e"]),
        );
        assert_eq!((lib.c_exports, lib.rust_exports), (3, 4));
        assert_eq!(lib.missing, names(&["a"]));
        assert_eq!(lib.extra, names(&["d", "e"]));
        // The counts of a program are those of each artifact that was compared.
        let report = ExportReport {
            artifacts: vec![lib],
        };
        let counts = ExportCounts {
            c_exports: 3,
            rust_exports: 4,
            missing_exports: 1,
            extra_exports: 2,
        };
        assert_eq!(
            report.counts(),
            ProgramExports {
                lib: Some(counts),
                bin: None
            }
        );
    }

    #[test]
    fn a_snapshot_without_c_source_is_not_measured() {
        let dir = tempfile::tempdir().unwrap();
        let program = ProgramSpec::library_only();
        let counts = measure(dir.path(), &program, &Artifacts::default());
        assert_eq!(counts, ProgramExports::default());
        assert!(!stage_manifest::meta_dir(dir.path())
            .join(EXPORTS_FILE)
            .exists());
    }

    /// The wiring: the C source of the snapshot is built with its own build files, so a function
    /// that they hide is not a C export, and the report is written. Needs cmake, a C compiler
    /// and nm.
    #[test]
    #[cfg_attr(miri, ignore)]
    fn a_snapshot_is_compared_with_its_own_c_source() {
        let dir = tempfile::tempdir().unwrap();
        let c_src = stage_manifest::c_source_dir(dir.path());
        std::fs::create_dir_all(&c_src).unwrap();
        std::fs::write(
            c_src.join("CMakeLists.txt"),
            "cmake_minimum_required(VERSION 3.14)\nproject(toy C)\n\
             add_library(toy SHARED toy.c)\n\
             set_target_properties(toy PROPERTIES C_VISIBILITY_PRESET hidden)\n",
        )
        .unwrap();
        std::fs::write(
            c_src.join("toy.c"),
            "#define API __attribute__((visibility(\"default\")))\n\
             int toy_internal(void) { return 1; }\n\
             API int toy_a(void) { return toy_internal(); }\n\
             API int toy_b(void) { return 2; }\n",
        )
        .unwrap();
        // The stand-in for the Rust library: it lacks toy_a and exports the hidden function.
        let other = dir.path().join("other.c");
        let rust_lib = dir.path().join("libtoy_rust.so");
        std::fs::write(
            &other,
            "int toy_b(void) { return 2; }\nint toy_internal(void) { return 1; }\n",
        )
        .unwrap();
        let status = std::process::Command::new("cc")
            .args(["-shared", "-fPIC", "-o"])
            .arg(&rust_lib)
            .arg(&other)
            .status()
            .unwrap();
        assert!(status.success());

        let program = ProgramSpec::library_only();
        measure(dir.path(), &program, &Artifacts::lib(&rust_lib));
        let file = stage_manifest::meta_dir(dir.path()).join(EXPORTS_FILE);
        let json: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(file).unwrap()).unwrap();
        let lib = &json["artifacts"][0];
        assert_eq!(lib["c_file"], "libtoy.so");
        assert_eq!(lib["missing"], serde_json::json!(["toy_a"]));
        assert_eq!(lib["extra"], serde_json::json!(["toy_internal"]));
    }
}
