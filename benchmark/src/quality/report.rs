//! The measurement's outputs: each snapshot's `.harvest/quality.json`,
//! `.harvest/unsafe_ops.tsv` and `.harvest/source_files.tsv`, the run's `quality.csv` with one headline row
//! per program, the two summary lines logged per program, and the run's
//! pooled summary.

use super::source_files::Layer;
use super::{
    per_1000_lines, ratio, Outcome, QualityReport, REPORT_FILE, SOURCE_FILES_FILE, UNSAFE_OPS_FILE,
};
use harvest_core::stage_manifest::meta_dir;
use serde::Serialize;
use std::path::Path;

/// The status an [`Outcome`] records, by itself (for the summary CSV). Its
/// serialized names follow the same convention as the `status` tag of
/// `Outcome`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Status {
    Measured,
    DoesNotCompile,
    NotRun,
}

impl<T> Outcome<T> {
    fn status(&self) -> Status {
        match self {
            Outcome::Measured { .. } => Status::Measured,
            Outcome::DoesNotCompile { .. } => Status::DoesNotCompile,
            Outcome::NotRun { .. } => Status::NotRun,
        }
    }
}

/// Writes the report, the operation list and the file list into the
/// snapshot's `.harvest/`.
pub(super) fn write(program_dir: &Path, report: &QualityReport) -> std::io::Result<()> {
    let dir = meta_dir(program_dir);
    std::fs::create_dir_all(&dir)?;
    std::fs::write(dir.join(REPORT_FILE), serde_json::to_string_pretty(report)?)?;
    let tsv = |name| {
        csv::WriterBuilder::new()
            .delimiter(b'\t')
            .from_path(dir.join(name))
    };
    let ops = report.safety.result().map_or(&[][..], |s| &s.ops);
    write_table(tsv(UNSAFE_OPS_FILE)?, ops, &UNSAFE_OPS_COLUMNS)?;
    write_table(
        tsv(SOURCE_FILES_FILE)?,
        &report.source_files,
        &SOURCE_FILES_COLUMNS,
    )
}

/// Writes `rows` with a header of `columns`, the field names of `T`.
fn write_table<T: Serialize>(
    mut w: csv::Writer<std::fs::File>,
    rows: impl IntoIterator<Item = T>,
    columns: &[&str],
) -> std::io::Result<()> {
    let mut empty = true;
    for row in rows {
        w.serialize(row)?;
        empty = false;
    }
    if empty {
        // Serialization writes the header with the first row; keep it for an
        // empty table too.
        w.write_record(columns)?;
    }
    w.flush()
}

/// Columns of [`UNSAFE_OPS_FILE`]: the fields of [`super::safety::UnsafeOp`], in
/// order.
const UNSAFE_OPS_COLUMNS: [&str; 11] = [
    "file",
    "line",
    "column",
    "end_line",
    "end_column",
    "kind",
    "callee",
    "in_unsafe_fn",
    "scope",
    "function",
    "target",
];

/// Columns of [`SOURCE_FILES_FILE`]: the fields of
/// [`super::source_files::SourceFile`], in order.
const SOURCE_FILES_COLUMNS: [&str; 5] = ["file", "layer", "rule", "code_lines", "unsafe_ops"];

pub(super) fn log_report(r: &QualityReport) {
    let counted_by = |what: &str, counter: &Option<String>| {
        counter.as_ref().map_or(String::new(), |counter| {
            format!("; {what} counted by {counter}")
        })
    };
    log::info!(
        "  {}{}{}",
        code_lines(
            r.c_code_lines,
            r.rust_code_lines.result().copied(),
            r.rust_lines_per_c_line()
        ),
        counted_by("C", &r.c_code_lines_counter),
        counted_by("Rust", &r.rust_code_lines_counter),
    );
    if let Err(why) = r.rust_code_lines.as_result() {
        log::info!("  Rust code lines: {why}");
    }
    match r.safety.as_result() {
        Ok(s) => log::info!(
            "  Safety: {} unsafe operations ({}; {} in exported functions, {} internal, {} \
             outside functions; {} raw-pointer dereferences, {}), {} more in \
             compiler-generated code",
            s.unsafe_ops,
            rate(r.per_1000_c_lines(s.unsafe_ops)),
            s.in_exported_functions,
            s.in_internal_functions,
            s.outside_functions,
            s.raw_pointer_derefs(),
            rate(r.per_1000_c_lines(s.raw_pointer_derefs())),
            s.compiler_generated.total(),
        ),
        Err(why) => log::info!("  Safety: {why}"),
    }
    match r.unsafe_code_lines.as_result() {
        Ok(lines) => {
            let percent = r.unsafe_code_lines_percent().unwrap_or(0.0);
            log::info!("  Unsafe code lines: {lines} ({percent:.1}% of the Rust code lines)");
        }
        Err(why) => log::info!("  Unsafe code lines: {why}"),
    }
    if let Some(layers) = &r.layers {
        let or_none = |v: Option<usize>| v.map_or("-".to_owned(), |v| v.to_string());
        let sums: Vec<String> = layers
            .iter()
            .map(|(layer, sums)| {
                format!(
                    "{} {} / {}",
                    layer_name(*layer),
                    or_none(sums.code_lines),
                    or_none(sums.unsafe_ops)
                )
            })
            .collect();
        log::info!(
            "  Safe-wrapper layers (code lines / unsafe operations): {}",
            sums.join(", ")
        );
    }
    match r.clippy.as_result() {
        Ok(i) => log::info!(
            "  Clippy: {} clippy lints ({}), {} rustc warnings; cognitive complexity \
             mean {:.2}, max {}",
            i.lints.clippy_lints,
            rate(r.per_1000_c_lines(i.lints.clippy_lints)),
            i.lints.rustc_warnings,
            i.cognitive_complexity.mean,
            i.cognitive_complexity.max,
        ),
        Err(why) => log::info!("  Clippy: {why}"),
    }
}

fn rate(per_1000_c_lines: Option<f64>) -> String {
    per_1000_c_lines.map_or("no C code lines".to_owned(), |v| {
        format!("{v:.1} per 1000 C code lines")
    })
}

/// The name of a layer in the log.
fn layer_name(layer: Layer) -> &'static str {
    match layer {
        Layer::Api => "API wrapper",
        Layer::Cli => "CLI wrapper",
        Layer::Wrap => "type wrapper",
        Layer::Internal => "internal",
        Layer::Other => "other",
    }
}

/// The two sizes and their quotient, for a log line.
fn code_lines(c: Option<usize>, rust: Option<usize>, rust_lines_per_c_line: Option<f64>) -> String {
    let counted = |n: Option<usize>| n.map_or("not counted".to_owned(), |n| n.to_string());
    let (c, rust) = (counted(c), counted(rust));
    let quotient = rust_lines_per_c_line.map_or(String::new(), |q| {
        format!(" (Rust lines / C lines = {q:.2})")
    });
    format!("C code lines {c}, Rust code lines {rust}{quotient}")
}

/// One row of [`super::SUMMARY_CSV`]; the field names are the column names.
/// Measurements that were not made leave their columns empty.
#[derive(Serialize)]
struct SummaryRow<'a> {
    program_name: &'a str,
    rustc: Option<&'a str>,
    c_code_lines: Option<usize>,
    rust_code_lines: Option<usize>,
    rust_lines_per_c_line: Option<String>,
    safety_status: Status,
    unsafe_ops: Option<usize>,
    unsafe_ops_per_1000_c_lines: Option<String>,
    raw_pointer_derefs: Option<usize>,
    raw_pointer_derefs_per_1000_c_lines: Option<String>,
    unsafe_ops_in_exported_functions: Option<usize>,
    unsafe_ops_in_internal_functions: Option<usize>,
    unsafe_ops_outside_functions: Option<usize>,
    unsafe_ops_in_unsafe_fn_bodies: Option<usize>,
    compiler_generated_ops_estimate: Option<usize>,
    unsafe_blocks: Option<usize>,
    clippy_status: Status,
    clippy_lints: Option<usize>,
    clippy_lints_per_1000_c_lines: Option<String>,
    rustc_warnings: Option<usize>,
    cognitive_complexity_mean: Option<String>,
    cognitive_complexity_max: Option<usize>,
    api_code_lines: Option<usize>,
    api_unsafe_ops: Option<usize>,
    cli_code_lines: Option<usize>,
    cli_unsafe_ops: Option<usize>,
    wrap_code_lines: Option<usize>,
    wrap_unsafe_ops: Option<usize>,
    internal_code_lines: Option<usize>,
    internal_unsafe_ops: Option<usize>,
    other_code_lines: Option<usize>,
    other_unsafe_ops: Option<usize>,
    unsafe_code_lines: Option<usize>,
    unsafe_code_lines_percent: Option<String>,
}

impl<'a> SummaryRow<'a> {
    fn new(name: &'a str, r: &'a QualityReport) -> Self {
        let two_places = |v: f64| format!("{v:.2}");
        let s = r.safety.result();
        let i = r.clippy.result();
        let layer = |layer| r.layers.as_ref().map(|layers| layers[&layer]);
        let lines = |l| layer(l).and_then(|sums| sums.code_lines);
        let ops = |l| layer(l).and_then(|sums| sums.unsafe_ops);
        Self {
            program_name: name,
            rustc: r.rustc.as_deref(),
            c_code_lines: r.c_code_lines,
            rust_code_lines: r.rust_code_lines.result().copied(),
            rust_lines_per_c_line: r.rust_lines_per_c_line().map(two_places),
            safety_status: r.safety.status(),
            unsafe_ops: s.map(|s| s.unsafe_ops),
            unsafe_ops_per_1000_c_lines: s
                .and_then(|s| r.per_1000_c_lines(s.unsafe_ops))
                .map(two_places),
            raw_pointer_derefs: s.map(|s| s.raw_pointer_derefs()),
            raw_pointer_derefs_per_1000_c_lines: s
                .and_then(|s| r.per_1000_c_lines(s.raw_pointer_derefs()))
                .map(two_places),
            unsafe_ops_in_exported_functions: s.map(|s| s.in_exported_functions),
            unsafe_ops_in_internal_functions: s.map(|s| s.in_internal_functions),
            unsafe_ops_outside_functions: s.map(|s| s.outside_functions),
            unsafe_ops_in_unsafe_fn_bodies: s.map(|s| s.in_unsafe_fn_bodies),
            compiler_generated_ops_estimate: s.map(|s| s.compiler_generated.total()),
            unsafe_blocks: s.map(|s| s.unsafe_blocks),
            clippy_status: r.clippy.status(),
            clippy_lints: i.map(|i| i.lints.clippy_lints),
            clippy_lints_per_1000_c_lines: i
                .and_then(|i| r.per_1000_c_lines(i.lints.clippy_lints))
                .map(two_places),
            rustc_warnings: i.map(|i| i.lints.rustc_warnings),
            cognitive_complexity_mean: i.map(|i| two_places(i.cognitive_complexity.mean)),
            cognitive_complexity_max: i.map(|i| i.cognitive_complexity.max),
            api_code_lines: lines(Layer::Api),
            api_unsafe_ops: ops(Layer::Api),
            cli_code_lines: lines(Layer::Cli),
            cli_unsafe_ops: ops(Layer::Cli),
            wrap_code_lines: lines(Layer::Wrap),
            wrap_unsafe_ops: ops(Layer::Wrap),
            internal_code_lines: lines(Layer::Internal),
            internal_unsafe_ops: ops(Layer::Internal),
            other_code_lines: lines(Layer::Other),
            other_unsafe_ops: ops(Layer::Other),
            unsafe_code_lines: r.unsafe_code_lines.result().copied(),
            unsafe_code_lines_percent: r.unsafe_code_lines_percent().map(two_places),
        }
    }
}

/// Columns of [`super::SUMMARY_CSV`]: the fields of [`SummaryRow`], in order.
const SUMMARY_COLUMNS: [&str; 34] = [
    "program_name",
    "rustc",
    "c_code_lines",
    "rust_code_lines",
    "rust_lines_per_c_line",
    "safety_status",
    "unsafe_ops",
    "unsafe_ops_per_1000_c_lines",
    "raw_pointer_derefs",
    "raw_pointer_derefs_per_1000_c_lines",
    "unsafe_ops_in_exported_functions",
    "unsafe_ops_in_internal_functions",
    "unsafe_ops_outside_functions",
    "unsafe_ops_in_unsafe_fn_bodies",
    "compiler_generated_ops_estimate",
    "unsafe_blocks",
    "clippy_status",
    "clippy_lints",
    "clippy_lints_per_1000_c_lines",
    "rustc_warnings",
    "cognitive_complexity_mean",
    "cognitive_complexity_max",
    "api_code_lines",
    "api_unsafe_ops",
    "cli_code_lines",
    "cli_unsafe_ops",
    "wrap_code_lines",
    "wrap_unsafe_ops",
    "internal_code_lines",
    "internal_unsafe_ops",
    "other_code_lines",
    "other_unsafe_ops",
    "unsafe_code_lines",
    "unsafe_code_lines_percent",
];

/// One headline row per program.
pub fn write_summary_csv(path: &Path, rows: &[(String, QualityReport)]) -> std::io::Result<()> {
    let w = csv::Writer::from_path(path)?;
    let rows = rows
        .iter()
        .map(|(name, report)| SummaryRow::new(name, report));
    write_table(w, rows, &SUMMARY_COLUMNS)
}

/// Code quality pooled over a run's programs: each metric sums its counts
/// over the programs where it was measured, and its rate divides the counts
/// by the C code lines of those of them that have a C count, so a rate
/// weights each program by the size of its C source.
#[derive(Debug, Default)]
pub struct QualitySummary {
    programs: usize,
    rust_code_lines: Pooled,
    safety: Pooled,
    raw_pointer_derefs: Pooled,
    clippy_lints: Pooled,
    rustc_warnings: usize,
}

/// One count summed over the programs where it was measured, and again over
/// those of them that have a C count: the pool of the rate.
#[derive(Debug, Default)]
struct Pooled {
    programs: usize,
    count: usize,
    rate_programs: usize,
    rate_count: usize,
    c_code_lines: usize,
}

impl Pooled {
    fn add(&mut self, count: usize, c_code_lines: Option<usize>) {
        self.programs += 1;
        self.count += count;
        if let Some(lines) = c_code_lines {
            self.rate_programs += 1;
            self.rate_count += count;
            self.c_code_lines += lines;
        }
    }

    fn per_1000_c_lines(&self) -> Option<f64> {
        per_1000_lines(self.rate_count, self.c_code_lines)
    }
}

impl QualitySummary {
    pub fn from_reports(reports: &[(String, QualityReport)]) -> Self {
        let mut summary = Self {
            programs: reports.len(),
            ..Self::default()
        };
        for (_, r) in reports {
            let c_lines = r.c_code_lines;
            if let Some(lines) = r.rust_code_lines.result() {
                summary.rust_code_lines.add(*lines, c_lines);
            }
            if let Some(s) = r.safety.result() {
                summary.safety.add(s.unsafe_ops, c_lines);
                summary
                    .raw_pointer_derefs
                    .add(s.raw_pointer_derefs(), c_lines);
            }
            if let Some(c) = r.clippy.result() {
                summary.clippy_lints.add(c.lints.clippy_lints, c_lines);
                summary.rustc_warnings += c.lints.rustc_warnings;
            }
        }
        summary
    }
}

/// Logs the run's code quality summary.
pub fn log_summary(summary: &QualitySummary) {
    let n = summary.programs;
    let line = |what: &str, p: &Pooled| {
        let rate = p
            .per_1000_c_lines()
            .map_or("no rate".to_owned(), |v| format!("{v:.1}"));
        format!(
            "  {what}: {} (measured in {}/{n} programs); {rate} per 1000 C code lines (pooled \
             over {}/{n} programs)",
            p.count, p.programs, p.rate_programs
        )
    };
    let sizes = &summary.rust_code_lines;
    log::info!("\nCode Quality (pooled over the programs measured):");
    log::info!(
        "  Rust code lines: {} (counted in {}/{n} programs)",
        sizes.count,
        sizes.programs
    );
    log::info!(
        "  With a C count ({}/{n} programs): {}",
        sizes.rate_programs,
        code_lines(
            Some(sizes.c_code_lines),
            Some(sizes.rate_count),
            ratio(sizes.rate_count, sizes.c_code_lines)
        )
    );
    log::info!("{}", line("Unsafe operations", &summary.safety));
    log::info!(
        "{}",
        line("Raw-pointer dereferences", &summary.raw_pointer_derefs)
    );
    log::info!(
        "{}, {} rustc warnings",
        line("Clippy lints", &summary.clippy_lints),
        summary.rustc_warnings
    );
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::quality::{safety, SUMMARY_CSV};

    #[test]
    fn status_names_match_the_outcome_tags() {
        let outcomes: [Outcome<u8>; 3] = [
            Outcome::Measured { result: 1 },
            Outcome::DoesNotCompile { errors: vec![] },
            Outcome::NotRun {
                reason: String::new(),
            },
        ];
        for o in outcomes {
            assert_eq!(
                serde_json::to_value(o.status()).unwrap(),
                serde_json::to_value(&o).unwrap()["status"]
            );
        }
    }

    #[test]
    fn unsafe_ops_columns_are_the_fields_serde_writes() {
        let op = safety::UnsafeOp {
            file: "src/lib.rs".into(),
            line: 1,
            column: 2,
            end_line: 1,
            end_column: 5,
            kind: safety::OpKind::DerefOfRawPointer,
            callee: None,
            in_unsafe_fn: false,
            scope: safety::OpScope::Internal,
            function: Some("f".into()),
            target: "x".into(),
        };
        let mut w = csv::WriterBuilder::new()
            .delimiter(b'\t')
            .from_writer(vec![]);
        w.serialize(&op).unwrap();
        let text = String::from_utf8(w.into_inner().unwrap()).unwrap();
        let mut lines = text.lines();
        assert_eq!(lines.next(), Some(UNSAFE_OPS_COLUMNS.join("\t").as_str()));
        assert_eq!(
            lines.next(),
            Some("src/lib.rs\t1\t2\t1\t5\tDerefOfRawPointer\t\tfalse\tinternal\tf\tx")
        );
    }

    #[test]
    #[cfg_attr(miri, ignore)]
    fn summary_csv_has_its_header_with_or_without_rows() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join(SUMMARY_CSV);
        let header = SUMMARY_COLUMNS.join(",");
        write_summary_csv(&path, &[]).unwrap();
        assert_eq!(std::fs::read_to_string(&path).unwrap(), header + "\n");
        let report = QualityReport {
            schema_version: 6,
            rustc: None,
            c_code_lines: Some(400),
            c_code_lines_counter: None,
            rust_code_lines: Outcome::Measured { result: 500 },
            rust_code_lines_counter: None,
            unsafe_code_lines: Outcome::Measured { result: 40 },
            layers: None,
            safety: Outcome::NotRun { reason: "x".into() },
            clippy: Outcome::NotRun { reason: "x".into() },
            source_files: Vec::new(),
        };
        write_summary_csv(&path, &[("p".into(), report.clone())]).unwrap();
        let text = std::fs::read_to_string(&path).unwrap();
        let mut lines = text.lines();
        assert_eq!(lines.next(), Some(SUMMARY_COLUMNS.join(",").as_str()));
        assert_eq!(
            lines.next(),
            Some("p,,400,500,1.25,not_run,,,,,,,,,,,not_run,,,,,,,,,,,,,,,,40,8.00")
        );

        let mut by_kind = std::collections::BTreeMap::new();
        by_kind.insert(safety::OpKind::DerefOfRawPointer, 3);
        by_kind.insert(safety::OpKind::CallToUnsafeFunction, 2);
        let measured = QualityReport {
            safety: Outcome::Measured {
                result: safety::SafetyReport {
                    unsafe_ops: 5,
                    by_kind,
                    in_exported_functions: 0,
                    in_internal_functions: 5,
                    outside_functions: 0,
                    in_unsafe_fn_bodies: 0,
                    in_safe_code: 5,
                    top_callees: Vec::new(),
                    compiler_generated: Default::default(),
                    unsafe_blocks: 1,
                    ops: Vec::new(),
                },
            },
            ..report
        };
        write_summary_csv(&path, &[("p".into(), measured)]).unwrap();
        let mut csv = csv::Reader::from_path(&path).unwrap();
        let row: std::collections::HashMap<String, String> =
            csv.deserialize().next().unwrap().unwrap();
        assert_eq!(row["unsafe_ops"], "5");
        assert_eq!(row["raw_pointer_derefs"], "3");
        assert_eq!(row["raw_pointer_derefs_per_1000_c_lines"], "7.50");
    }

    #[test]
    fn a_program_without_a_c_count_is_left_out_of_the_rate_pool() {
        let mut pooled = Pooled::default();
        pooled.add(30, Some(2000));
        pooled.add(500, None);
        assert_eq!((pooled.programs, pooled.count), (2, 530));
        assert_eq!((pooled.rate_programs, pooled.c_code_lines), (1, 2000));
        assert_eq!(pooled.per_1000_c_lines(), Some(15.0));
        assert_eq!(Pooled::default().per_1000_c_lines(), None);
    }
}
