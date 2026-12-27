//! Code quality of a translated crate, graded alongside its tests: safety
//! (operations that require `unsafe`) and clippy metrics (rustc warnings,
//! clippy lints, cognitive complexity). Both follow DARPA TRACTOR's
//! automated metrics; see [`safety`] and [`clippy`] for the methods.
//!
//! Sizes are code lines counted by cloc: the C source's, and the Rust
//! files the crate compiles ([`code_lines`]). The Rust code lines in unsafe
//! blocks and functions are counted too ([`unsafe_lines`]), to compare with
//! work that reports them.
//!
//! Measurements run on scratch copies of the snapshot's package and never
//! modify it. Each program gets `.harvest/quality.json` (the full report),
//! `.harvest/unsafe_ops.tsv` (one row per unsafe operation, for audit) and
//! `.harvest/source_files.tsv` (one row per compiled file, with its layer
//! for a safe-wrapper crate; see [`source_files`]); the run root gets
//! `quality.csv` with one headline row per program. A
//! measurement that cannot be made is recorded as such and never affects the
//! test grade.

pub mod clippy;
pub mod code_lines;
mod report;
pub mod safety;
mod scratch;
pub mod source;
pub mod source_files;
mod strip;
pub mod unsafe_lines;

use clippy::ClippyReport;
use harvest_core::stage_manifest::{c_source_dir, StageManifest};
use safety::SafetyReport;
use serde::Serialize;
use source_files::{Layer, LayerSums, Rule, SourceFile};
use std::collections::BTreeMap;
use std::path::Path;

pub use report::{log_summary, write_summary_csv, QualitySummary};

/// Full report, in the snapshot's `.harvest/`.
pub const REPORT_FILE: &str = "quality.json";
/// Unsafe operations one per row, in the snapshot's `.harvest/`.
pub const UNSAFE_OPS_FILE: &str = "unsafe_ops.tsv";
/// Compiled files one per row, in the snapshot's `.harvest/`.
pub const SOURCE_FILES_FILE: &str = "source_files.tsv";
/// Headline row per program, at the run's output root.
pub const SUMMARY_CSV: &str = "quality.csv";

/// Why a measurement has no result.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum MeasureError {
    /// The measurement could not be carried out (no manifest, cargo or
    /// clippy unavailable, I/O).
    NotRun(String),
    /// The crate has compile errors under the measurement. For safety this
    /// includes any error the rewrite provokes besides E0133, because rustc
    /// then skips whole functions and the count would be silently low.
    DoesNotCompile(Vec<String>),
}

impl MeasureError {
    /// For `map_err`: the error, prefixed with what was being done, as
    /// [`MeasureError::NotRun`].
    fn not_run<E: std::fmt::Display>(what: &'static str) -> impl Fn(E) -> Self {
        move |e| Self::NotRun(format!("{what}: {e}"))
    }
}

/// A measurement's result, as recorded in the report.
#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum Outcome<T> {
    Measured { result: T },
    DoesNotCompile { errors: Vec<String> },
    NotRun { reason: String },
}

impl<T> Outcome<T> {
    pub fn result(&self) -> Option<&T> {
        match self {
            Outcome::Measured { result } => Some(result),
            _ => None,
        }
    }

    /// The result, or a one-line account of why there is none.
    pub fn as_result(&self) -> Result<&T, String> {
        match self {
            Outcome::Measured { result } => Ok(result),
            Outcome::DoesNotCompile { errors } => Err(format!(
                "not measured, {} compile error(s); first: {}",
                errors.len(),
                errors
                    .first()
                    .map(|e| e.lines().next().unwrap_or(""))
                    .unwrap_or("")
            )),
            Outcome::NotRun { reason } => Err(format!("not measured: {reason}")),
        }
    }
}

impl<T> From<Result<T, MeasureError>> for Outcome<T> {
    fn from(r: Result<T, MeasureError>) -> Self {
        match r {
            Ok(result) => Outcome::Measured { result },
            Err(MeasureError::DoesNotCompile(errors)) => Outcome::DoesNotCompile { errors },
            Err(MeasureError::NotRun(reason)) => Outcome::NotRun { reason },
        }
    }
}

/// Code quality of one package.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct QualityReport {
    pub schema_version: u32,
    /// `rustc --version` the measurement compiled with.
    pub rustc: Option<String>,
    /// Code lines of the C sources and headers that the snapshot translated
    /// (`.harvest/c_src`), as cloc counts them (see
    /// [`harvest_bench::c_code_lines`]): the denominator of the
    /// per-1000-lines rates, the same for every translation of one C source.
    /// None when the snapshot has no C source or cloc is not available.
    pub c_code_lines: Option<usize>,
    /// The program that counted `c_code_lines` and its version, for example
    /// `cloc 2.06`.
    pub c_code_lines_counter: Option<String>,
    /// Code lines of the files the library, binaries and build script
    /// compile, as cloc counts them (see [`code_lines`]).
    pub rust_code_lines: Outcome<usize>,
    /// The program that counted `rust_code_lines` and its version.
    pub rust_code_lines_counter: Option<String>,
    /// The part of `rust_code_lines` in `unsafe` blocks and `unsafe fn`
    /// bodies (see [`unsafe_lines`]).
    pub unsafe_code_lines: Outcome<usize>,
    /// Code lines and unsafe operations of each layer, for a crate
    /// translated with `--safe-wrapper`; they sum to the totals.
    pub layers: Option<BTreeMap<Layer, LayerSums>>,
    pub safety: Outcome<SafetyReport>,
    pub clippy: Outcome<ClippyReport>,
    /// The compiled files, written to their own file rather than the
    /// report.
    #[serde(skip)]
    pub source_files: Vec<SourceFile>,
}

impl QualityReport {
    /// `count` per 1000 C code lines; None without a C count.
    pub fn per_1000_c_lines(&self, count: usize) -> Option<f64> {
        per_1000_lines(count, self.c_code_lines?)
    }

    /// Rust code lines divided by C code lines; None without both counts.
    pub fn rust_lines_per_c_line(&self) -> Option<f64> {
        ratio(*self.rust_code_lines.result()?, self.c_code_lines?)
    }

    /// Percent of the Rust code lines that are unsafe code lines; None
    /// without both counts.
    pub fn unsafe_code_lines_percent(&self) -> Option<f64> {
        ratio(
            *self.unsafe_code_lines.result()?,
            *self.rust_code_lines.result()?,
        )
        .map(|share| share * 100.0)
    }
}

/// `count` per 1000 of `lines`; None when there are no lines.
fn per_1000_lines(count: usize, lines: usize) -> Option<f64> {
    ratio(count, lines).map(|per_line| per_line * 1000.0)
}

/// `count / lines`; None when there are no lines.
fn ratio(count: usize, lines: usize) -> Option<f64> {
    (lines > 0).then(|| count as f64 / lines as f64)
}

/// Measures the package of the snapshot program directory `program_dir`.
pub fn measure(program_dir: &Path) -> QualityReport {
    let safe_wrapper =
        StageManifest::read_from_dir(program_dir).is_ok_and(|m| m.translated_with_safe_wrapper());
    let (sources, clippy) = match prepare(program_dir) {
        Err(e) => (Sources::not_run(e.clone()), Err(e)),
        Ok((scratch, pkg)) => {
            let clippy = clippy::measure(&scratch, &pkg);
            (measure_sources(&scratch, &pkg), clippy)
        }
    };
    let Sources {
        files,
        lines,
        unsafe_lines,
        safety,
    } = sources;
    let c_code_lines = count_c_code_lines(program_dir);
    let rust_code_lines_counter = lines.as_ref().ok().map(|l| l.counter.clone());
    if let (Some(c), Some(rust)) = (&c_code_lines, &rust_code_lines_counter) {
        if c.counter != *rust {
            log::warn!(
                "  C code lines counted by {}, Rust code lines by {rust}: the sizes may not compare",
                c.counter
            );
        }
    }
    let source_files = source_files::table(
        &files,
        safe_wrapper,
        lines.as_ref().ok().map(|l| &l.by_file),
        safety.as_ref().ok().map(|s| s.ops.as_slice()),
    );
    let layers = safe_wrapper
        .then(|| source_files::layer_sums(&source_files, lines.is_ok(), safety.is_ok()));
    QualityReport {
        schema_version: 6,
        rustc: scratch::rustc_version(program_dir),
        c_code_lines: c_code_lines.as_ref().map(|c| c.count),
        c_code_lines_counter: c_code_lines.map(|c| c.counter),
        rust_code_lines: lines.map(|l| l.count).into(),
        rust_code_lines_counter,
        unsafe_code_lines: unsafe_lines.into(),
        layers,
        safety: safety.into(),
        clippy: clippy.into(),
        source_files,
    }
}

/// What [`measure_sources`] finds.
struct Sources {
    /// Each compiled file and its layer.
    files: Vec<(String, (Layer, Rule))>,
    lines: Result<code_lines::RustCodeLines, MeasureError>,
    unsafe_lines: Result<usize, MeasureError>,
    safety: Result<SafetyReport, MeasureError>,
}

impl Sources {
    fn not_run(e: MeasureError) -> Self {
        Self {
            files: Vec::new(),
            lines: Err(e.clone()),
            unsafe_lines: Err(e.clone()),
            safety: Err(e),
        }
    }
}

/// The code lines, the unsafe ones among them and the safety of the files the
/// crate compiles, and the layer of each file. Only those files count: the
/// package directory also holds files the crate does not compile, such as
/// agent tooling.
fn measure_sources(scratch: &scratch::ScratchArea, pkg: &scratch::Package) -> Sources {
    let paths = match pkg.compiled_sources() {
        Ok(paths) => paths,
        Err(e) => return Sources::not_run(e),
    };
    let lines = code_lines::count(&pkg.root, &scratch.path().join("cloc_files.txt"), &paths);
    let texts = paths
        .into_iter()
        .map(|rel_path| {
            std::fs::read_to_string(pkg.root.join(&rel_path))
                .map(|text| (rel_path, text))
                .map_err(MeasureError::not_run("read source"))
        })
        .collect::<Result<Vec<_>, _>>();
    let texts = match texts {
        Ok(texts) => texts,
        Err(e) => {
            return Sources {
                files: Vec::new(),
                lines,
                unsafe_lines: Err(e.clone()),
                safety: Err(e),
            }
        }
    };
    let analyzed: Vec<_> = texts
        .iter()
        .map(|(rel_path, text)| source::analyze(rel_path.clone(), text))
        .collect();
    let files = texts
        .into_iter()
        .map(|(rel_path, text)| {
            let layer = source_files::classify(&rel_path, &text);
            (rel_path, layer)
        })
        .collect();
    let unsafe_lines = lines
        .as_ref()
        .map_err(MeasureError::clone)
        .and_then(|lines| unsafe_lines::total(&analyzed, lines));
    Sources {
        files,
        lines,
        unsafe_lines,
        safety: safety::measure(scratch, pkg, &analyzed),
    }
}

/// The C code lines of the C source the snapshot carries, counted by cloc.
/// Without a C source or without cloc there is no count; the reason is
/// logged.
fn count_c_code_lines(program_dir: &Path) -> Option<harvest_bench::CCodeLines> {
    harvest_bench::c_code_lines(&c_source_dir(program_dir))
        .inspect_err(|e| {
            log::warn!("  C code lines not counted, so no rates per 1000 C code lines: {e}")
        })
        .ok()
}

/// The scratch area and the untouched copy of the package every
/// measurement starts from.
fn prepare(program_dir: &Path) -> Result<(scratch::ScratchArea, scratch::Package), MeasureError> {
    if !program_dir.join("Cargo.toml").is_file() {
        return Err(MeasureError::NotRun("no Cargo.toml".into()));
    }
    // Cargo runs inside the copies, so every path handed to it (target
    // directory, clippy configuration, path dependencies) must be absolute.
    let program_dir =
        std::path::absolute(program_dir).map_err(MeasureError::not_run("resolve path"))?;
    let scratch = scratch::ScratchArea::create(&program_dir)?;
    let pkg = scratch.copy_package(&program_dir, "pristine")?;
    Ok((scratch, pkg))
}

/// Measures the program in `program_dir`, writes its report into the
/// snapshot's `.harvest/` and logs its summary lines. Failures are logged,
/// never returned: quality never changes a run's outcome.
pub fn grade_program(program_dir: &Path) -> QualityReport {
    let name = program_dir
        .file_name()
        .unwrap_or_default()
        .to_string_lossy();
    let report = measure(program_dir);
    if let Err(e) = report::write(program_dir, &report) {
        log::warn!("  Failed to write the quality report of {name}: {e}");
    }
    log::info!("\nCode quality of {name}:");
    report::log_report(&report);
    report
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn outcome_records_why_a_measurement_is_missing() {
        let o: Outcome<u8> = Err(MeasureError::DoesNotCompile(vec!["E0425".into()])).into();
        assert_eq!(
            serde_json::to_value(&o).unwrap(),
            serde_json::json!({"status": "does_not_compile", "errors": ["E0425"]})
        );
        let o: Outcome<u8> = Ok(3).into();
        assert_eq!(
            serde_json::to_value(&o).unwrap(),
            serde_json::json!({"status": "measured", "result": 3})
        );
    }

    #[test]
    fn rates_are_per_thousand_c_code_lines() {
        let r = QualityReport {
            schema_version: 6,
            rustc: None,
            c_code_lines: Some(2000),
            c_code_lines_counter: None,
            rust_code_lines: Outcome::Measured { result: 3000 },
            rust_code_lines_counter: None,
            unsafe_code_lines: Outcome::Measured { result: 150 },
            layers: None,
            safety: Outcome::NotRun { reason: "x".into() },
            clippy: Outcome::NotRun { reason: "x".into() },
            source_files: Vec::new(),
        };
        assert_eq!(r.per_1000_c_lines(500), Some(250.0));
        assert_eq!(r.rust_lines_per_c_line(), Some(1.5));
        assert_eq!(r.unsafe_code_lines_percent(), Some(5.0));
        for c_code_lines in [None, Some(0)] {
            let no_c = QualityReport {
                c_code_lines,
                ..r.clone()
            };
            assert_eq!(no_c.per_1000_c_lines(5), None);
            assert_eq!(no_c.rust_lines_per_c_line(), None);
        }
    }

    #[test]
    #[cfg_attr(miri, ignore)]
    fn a_directory_without_a_manifest_is_not_run() {
        let dir = tempfile::tempdir().unwrap();
        let report = measure(dir.path());
        assert!(matches!(report.rust_code_lines, Outcome::NotRun { .. }));
        assert!(matches!(report.safety, Outcome::NotRun { .. }));
        assert!(matches!(report.clippy, Outcome::NotRun { .. }));
    }
}
