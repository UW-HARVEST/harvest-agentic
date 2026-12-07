mod cli;
mod error;
mod harness;
mod io;
mod ir_utils;
mod logger;
mod runner;
mod stats;
use crate::cli::{Args, TestHarness, TestPart};
use crate::error::HarvestResult;
use crate::harness::{
    build_config, cleanup_benchmarks, default_config, parse_benchmark_dir, parse_test_vectors,
    prepare_run_dir, validate_binary_output, TestCase,
};
use crate::io::{
    collect_program_dirs, ensure_output_directory, log_failing_programs, log_found_programs,
    log_summary_stats, validate_input_directory, write_csv_results, write_error_file,
};
use crate::ir_utils::{cargo_build_result, external_test_suite, raw_cargo_package, raw_source};
use crate::logger::TeeLogger;
use crate::stats::{ProgramEvalStats, SummaryStats, TestResult, TestType};
use clap::Parser;
use harvest_benchmark::quality;
use harvest_core::config::{AgentKind, Profile, Stage};
use harvest_core::stage_manifest::{self, RunRecord, StageManifest};
use harvest_core::utils::get_version;
use harvest_core::HarvestIR;
use harvest_translate::{transpile, util::set_user_only_umask};
use regex::Regex;
use std::fs::{File, OpenOptions};
use std::path::{Path, PathBuf};
use std::sync::Arc;

/// Encapsulate important results from transpilation
pub struct TranspilationResult {
    translation_success: bool,
    build_success: bool,
    build_error: Option<String>,
    /// The resolved settings of the run (see [`harvest_translate::effective_config`]), for the
    /// stage manifest.
    run_config: serde_json::Value,
    /// The profile of the run, from its resolved configuration, for the stage manifest.
    profile: Profile,
}

impl TranspilationResult {
    /// Extract relevant info from HarvestIR
    pub fn from_ir(ir: &HarvestIR, run_config: serde_json::Value, profile: Profile) -> Self {
        let translation_success = raw_cargo_package(ir).is_ok();
        let (build_success, build_error) = match cargo_build_result(ir) {
            // Empty artifacts list indicates build succeeded but produced no output
            Ok(artifacts) if artifacts.is_empty() => (
                false,
                Some("Build succeeded but produced no artifacts".to_string()),
            ),
            Ok(_) => (true, None),
            Err(err) => (false, Some(err.clone())),
        };

        Self {
            translation_success,
            build_success,
            build_error,
            run_config,
            profile,
        }
    }
}

/// The configuration of the pipeline run for one program, whose output directory is
/// `output_dir`.
fn pipeline_config(
    program_run: &ProgramRun,
    output_dir: &Path,
    config_overrides: &[String],
    opts: &RunOptions,
) -> harvest_core::config::Config {
    let args: Arc<harvest_translate::cli::Args> = harvest_translate::cli::Args {
        input: Some(program_run.c_source_dir.clone()),
        output: Some(output_dir.to_path_buf()),
        print_config_path: false,
        config: config_overrides.to_vec(),
        force: false,
        modular: opts.modular,
        agentic: (!opts.stages.is_empty()).then(|| opts.stages.clone()),
        stage_input: program_run.stage_input.clone(),
        agentic_agent: opts.agent,
        baseline: opts.baseline,
        dry_run: opts.dry_run,
    }
    .into();
    let mut config = harvest_translate::cli::initialize(args).expect("Failed to generate config");
    if config.log_filter.is_empty() {
        config.log_filter = "off".to_owned(); // Disable console logging in harvest_translate
    }
    config
}

/// Translates the C source of a program to a Rust Cargo project using harvest_translate
pub fn translate_c_directory_to_rust_project(
    program_run: &ProgramRun,
    output_dir: &Path,
    config_overrides: &[String],
    opts: &RunOptions,
) -> TranspilationResult {
    let config = pipeline_config(program_run, output_dir, config_overrides, opts);
    let run_config = harvest_translate::effective_config(&config).unwrap_or_else(|e| {
        log::warn!("Cannot resolve the tool configuration for the stage manifest: {e}");
        serde_json::Value::Null
    });
    let profile = config.profile;
    /*
    TODO: This isn't general anyway, only logs a single tool's parameters

    let tool_config = &config.tools.raw_source_to_cargo_llm;
    log::info!(
        "Translating code using {}:{} with max tokens: {}",
        tool_config.backend,
        tool_config.model,
        tool_config.max_tokens
    );*/
    match transpile(config.into()) {
        Ok(ir) => {
            // Re-emit the read-only reference inputs, so this output stands on
            // its own as the next stage's (and the grader's) input.
            write_snapshot_references(output_dir, &ir);
            TranspilationResult::from_ir(&ir, run_config, profile)
        }
        Err(e) => {
            log::error!("Failed to transpile (full error): {:#?}", e);
            TranspilationResult {
                translation_success: false,
                build_success: false,
                build_error: Some(format!("Failed to transpile: {}", e)),
                run_config,
                profile,
            }
        }
    }
}

/// Options shared by every program in a benchmark run.
pub struct RunOptions {
    pub config_overrides: Vec<String>,
    pub timeout: Option<u64>,
    pub modular: bool,
    /// Agentic stages of this run, in pipeline order. Empty = non-agentic.
    pub stages: Vec<Stage>,
    pub agent: Option<AgentKind>,
    pub model: Option<String>,
    pub subagent_model: Option<String>,
    pub effort: Option<String>,
    /// The baseline arm that the agentic stages run as. `None`: the HARVEST pipeline.
    pub baseline: Option<Profile>,
    pub no_teamclaude: bool,
    pub test_harness: TestHarness,
    pub verify_harness: crate::cli::VerifyHarness,
    pub no_tab2rust: bool,
    pub safe_wrapper: bool,
    pub no_fuzz: bool,
    pub tool_wishlist: bool,
    pub force: bool,
    /// Render what the agent of the stage would receive, and start no agent.
    pub dry_run: bool,
}

impl RunOptions {
    fn has(&self, stage: Stage) -> bool {
        self.stages.contains(&stage)
    }
}

/// One program's work item, with every input already resolved to a concrete
/// location. A run that starts at translate reads them from the bench test
/// case; a run that resumes reads them from the snapshot, which carries its
/// own copies — that is what lets a snapshot be graded and refined after the
/// bench directory has moved or changed.
pub struct ProgramRun {
    pub name: String,
    /// C source root, handed to the pipeline as `config.input`: the bench
    /// `test_case/`, or the snapshot's `.harvest/c_src/`.
    pub c_source_dir: PathBuf,
    /// Directory whose children are the external test suite directories: the
    /// bench program directory, or the snapshot's `.harvest/suite/`.
    /// `None` when the test case ships no external suite.
    pub suite_root: Option<PathBuf>,
    /// The snapshot the first stage loads its `CargoPackage` from, if resuming.
    pub stage_input: Option<PathBuf>,
    /// Run history carried over from the input snapshot.
    pub prior_runs: Vec<RunRecord>,
    /// Bench test case this lineage came from, and the revision of the bench
    /// checkout it was taken at. Provenance only, carried forward unchanged.
    pub bench_program: String,
    pub bench_revision: Option<String>,
    /// Test-Corpus checkout for the toolchain contract, from the input
    /// snapshot's manifest or detected now.
    pub test_corpus_root: Option<PathBuf>,
}

/// Returns whether the directory is occupied, so a caller allowed through
/// by `--force` knows it is reusing one.
fn guard_occupied(dir: &Path, force: bool) -> HarvestResult<bool> {
    let occupied = std::fs::read_dir(dir)
        .map(|mut entries| entries.next().is_some())
        .unwrap_or(false);
    if occupied && !force {
        return Err(format!(
            "output directory {} is not empty; pass --force to overwrite it",
            dir.display()
        )
        .into());
    }
    Ok(occupied)
}

/// Makes `output_dir` ready to receive a snapshot: it must not already hold
/// one run's results when a second run writes into it.
fn prepare_output_dir(output_dir: &Path, force: bool) -> HarvestResult<()> {
    if guard_occupied(output_dir, force)? {
        log::warn!("--force: erasing existing {}", output_dir.display());
        std::fs::remove_dir_all(output_dir)?;
    }
    std::fs::create_dir_all(output_dir)?;
    Ok(())
}

/// Run all benchmarks for a list of programs
pub fn run_all_benchmarks(
    program_runs: &[ProgramRun],
    output_dir: &Path,
    opts: &RunOptions,
) -> HarvestResult<(Vec<ProgramEvalStats>, QualityReports)> {
    // Process all examples
    let mut results = Vec::new();
    let mut quality_reports = Vec::new();
    let total_examples = program_runs.len();

    for (i, program_run) in program_runs.iter().enumerate() {
        log::error!("\n{}", "=".repeat(80));
        log::info!("Processing example {} of {}", i + 1, total_examples);
        log::info!("{}", "=".repeat(80));

        let result = benchmark_single_program(program_run, output_dir, opts);
        if result.translation_success {
            let report = quality::grade_program(&output_dir.join(&result.program_name));
            quality_reports.push((result.program_name.clone(), report));
        }
        results.push(result);
    }

    Ok((results, quality_reports))
}

/// The code quality report of each program, by name.
type QualityReports = Vec<(String, quality::QualityReport)>;

/// Writes the read-only reference inputs the IR is carrying into the output
/// program directory, replacing whatever was there.
fn write_snapshot_references(output_dir: &Path, ir: &HarvestIR) {
    let replace = |dest: PathBuf, what: &str, write: &dyn Fn(&Path) -> std::io::Result<()>| {
        if dest.exists() {
            if let Err(e) = std::fs::remove_dir_all(&dest) {
                log::warn!("Failed to clear stale {what} at {}: {e}", dest.display());
                return;
            }
        }
        if let Err(e) = write(&dest) {
            log::warn!("Failed to write {what} to {}: {e}", dest.display());
        }
    };
    match raw_source(ir) {
        Ok(c_source) => replace(
            stage_manifest::c_source_dir(output_dir),
            "C source",
            &|dest| c_source.materialize(dest),
        ),
        Err(e) => log::warn!("Failed to retrieve C source from IR: {e}"),
    }
    if let Some(suite) = external_test_suite(ir) {
        replace(
            stage_manifest::suite_dir(output_dir),
            "test suite",
            &|dest| suite.dir.materialize(dest),
        );
    }
}

/// Stamps the output program directory with a stage manifest. The manifest is
/// provenance, not protocol — the layout is what a later run reads — so a
/// failure here is logged rather than fatal.
fn write_stage_manifest(
    output_dir: &Path,
    run: &ProgramRun,
    opts: &RunOptions,
    translation: &TranspilationResult,
) {
    // Each stage records here the read-only inputs that its agent changed.
    let reference_modified = std::fs::read_dir(
        stage_manifest::meta_dir(output_dir).join(stage_manifest::REFERENCE_MODIFIED_DIR),
    )
    .map(|entries| {
        let mut names: Vec<String> = entries
            .flatten()
            .flat_map(|stage| std::fs::read_dir(stage.path()).ok())
            .flat_map(|refs| refs.flatten())
            .map(|r| r.file_name().to_string_lossy().into_owned())
            .collect();
        names.sort();
        names.dedup();
        names
    })
    .unwrap_or_default();
    if !reference_modified.is_empty() {
        log::warn!(
            "An agent changed read-only input(s): {}. The change does not reach the output \
             (see {}/{}/). Treat this run's results with suspicion.",
            reference_modified.join(", "),
            stage_manifest::HARVEST_META_DIR,
            stage_manifest::REFERENCE_MODIFIED_DIR
        );
    }

    // Resuming appends this invocation to the input snapshot's history.
    let mut runs = run.prior_runs.clone();
    runs.push(RunRecord {
        stages: opts.stages.clone(),
        profile: translation.profile,
        argv: std::env::args().collect(),
        cwd: std::env::current_dir().unwrap_or_default(),
        harvest_version: get_version().to_owned(),
        // Re-read rather than carried: the checkout can move under a resumed run.
        test_corpus_revision: run
            .test_corpus_root
            .as_ref()
            .and_then(harvest_core::utils::git_revision),
        reference_modified,
        arm_summary: stage_manifest::arm_summaries(output_dir, translation.profile, &opts.stages),
        created_unix: std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0),
        config: translation.run_config.clone(),
    });
    let manifest = StageManifest {
        schema_version: 2,
        bench_program: run.bench_program.clone(),
        bench_revision: run.bench_revision.clone(),
        test_corpus_root: run.test_corpus_root.clone(),
        runs,
    };
    match manifest.write_to_dir(output_dir) {
        Ok(()) => log::info!(
            "Stage manifest written to {}",
            stage_manifest::meta_dir(output_dir)
                .join(stage_manifest::STAGE_MANIFEST_FILE)
                .display()
        ),
        Err(e) => log::warn!("Failed to write stage manifest: {e}"),
    }
}

/// Which harness grades a program's tests. Resolved once from the CLI choice
/// and the suite the snapshot carries; both the fresh-run and the re-grade
/// paths dispatch on this instead of re-deriving it.
#[derive(Debug)]
enum ValidationHarness {
    /// GoogleTest suite; carries the resolved `gtest_suite/` directory.
    Gtest { suite_dir: PathBuf },
    /// cando2 library validation (`runner/` + JSON vectors via FFI).
    Library,
    /// Run the `driver` binary directly against JSON vectors.
    Binary,
}

impl ValidationHarness {
    /// The per-test timeout in seconds when `--timeout` is not given. Test-Corpus vectors get
    /// the default of the TRACTOR test runner. A GoogleTest suite takes its budgets from its
    /// `manifest.json`; this is only the fallback for the tests that it gives no budget.
    fn default_timeout(&self) -> u64 {
        match self {
            Self::Gtest { .. } => 10,
            Self::Library | Self::Binary => 120,
        }
    }
}

/// Resolves which validation harness grades `suite_root`.
///
/// In auto mode a gtest suite wins; without one, a cando2 `runner/` means
/// library validation, otherwise the driver binary runs against test_vectors.
/// Explicit `--test-harness lib|bin` overrides it.
fn select_validation_harness(
    requested: TestHarness,
    suite_root: &Path,
) -> Result<ValidationHarness, String> {
    let gtest_available = matches!(
        load_test_suite::detect_kind(suite_root, None),
        Ok(full_source::TestSuiteKind::Gtest)
    );
    let use_gtest = match requested {
        TestHarness::Gtest if !gtest_available => {
            return Err(format!(
                "--test-harness gtest requested, but {} carries no gtest_suite/",
                suite_root.display()
            ));
        }
        TestHarness::Gtest => true,
        TestHarness::Auto => gtest_available,
        TestHarness::Lib | TestHarness::Bin => false,
    };
    if use_gtest {
        return Ok(ValidationHarness::Gtest {
            suite_dir: suite_root.join(harness::gtest::GTEST_SUITE_DIR),
        });
    }
    let use_library = match requested {
        TestHarness::Lib => true,
        TestHarness::Bin => false,
        TestHarness::Auto | TestHarness::Gtest => runner_dir_exists(suite_root),
    };
    Ok(if use_library {
        ValidationHarness::Library
    } else {
        ValidationHarness::Binary
    })
}

/// The `runner/` directory of a cando2 library suite (the first entry of
/// [`full_source::TestSuiteKind::Lib`]'s directory set).
fn runner_dir_exists(suite_root: &Path) -> bool {
    suite_root
        .join(full_source::TestSuiteKind::Lib.dirs()[0])
        .is_dir()
}

/// Builds the `driver` binary of the crate in `crate_dir` in each build configuration the
/// vectors use, runs it on each vector in the vector's working directory, and outputs the
/// results/errors.
fn run_test_validation(
    crate_dir: &Path,
    vectors_dir: &Path,
    test_cases: &[TestCase],
    timeout: u64,
) -> HarvestResult<(Vec<TestResult>, Vec<String>)> {
    let mut drivers = build_config::build_all(crate_dir, vectors_dir, test_cases)?;
    for driver in drivers.values_mut() {
        driver.push("driver");
        *driver = driver
            .canonicalize()
            .map_err(|e| format!("driver binary not found at {}: {e}", driver.display()))?;
    }

    let mut test_results = Vec::new();
    let mut error_messages = Vec::new();

    log::info!("Validating Rust binary outputs against test cases...");

    for (i, test_case) in test_cases.iter().enumerate() {
        if test_case.has_ub.is_some() {
            log::info!(
                "Skipping test case {} ({} of {})",
                test_case.filename,
                i + 1,
                test_cases.len()
            );
            test_results.push(TestResult {
                filename: test_case.filename.clone(),
                passed: true,
                skipped: true,
                test_type: TestType::Bin,
            });
            continue;
        }
        log::info!(
            "Running test case {} ({} of {})...",
            test_case.filename,
            i + 1,
            test_cases.len()
        );

        log::info!(
            "Validating output for test case with args: {:?} stdin: {:?}",
            test_case.argv,
            test_case.stdin,
        );

        let outcome = prepare_run_dir(vectors_dir, test_case).and_then(|(_run_dir, cwd)| {
            validate_binary_output(&drivers[test_case.config()], test_case, &cwd, Some(timeout))
        });
        match outcome {
            Ok(()) => {
                test_results.push(TestResult {
                    filename: test_case.filename.clone(),
                    passed: true,
                    skipped: false,
                    test_type: TestType::Bin,
                });
                log::info!("✅ Test case {} passed", test_case.filename);
            }
            Err(e) => {
                test_results.push(TestResult {
                    filename: test_case.filename.clone(),
                    passed: false,
                    skipped: false,
                    test_type: TestType::Bin,
                });
                let error = format!("Test case {} failed: {}", test_case.filename, e);
                error_messages.push(error);
                log::info!("❌ Test case {} failed: {}", test_case.filename, e);
            }
        }
    }

    Ok((test_results, error_messages))
}

/// The config overrides of the pipeline run for one program, whose output directory is
/// `output_dir`: those of the command line, and the per-stage tool config for the agentic
/// stages that run in this invocation.
fn pipeline_overrides(
    program_run: &ProgramRun,
    output_root_dir: &Path,
    output_dir: &Path,
    opts: &RunOptions,
) -> Vec<String> {
    // The output.log path lets each tool append the agent's full JSON trace
    // to the same log file as benchmark messages.
    let output_log_path = output_root_dir.join("output.log");
    let meta_dir = stage_manifest::meta_dir(output_dir);
    let reference_modified_dir = meta_dir.join(stage_manifest::REFERENCE_MODIFIED_DIR);
    let prompts_dir = meta_dir.join(stage_manifest::PROMPTS_DIR);
    let mut effective_overrides = opts.config_overrides.clone();
    if opts.no_teamclaude {
        effective_overrides.push("teamclaude=false".to_owned());
    }
    // Stage-uniform settings apply to every agentic stage running in this
    // invocation; use -c tools.<tool>.<key>=... for per-stage overrides.
    let stage_overrides = |overrides: &mut Vec<String>, tool: &str, stage: Stage| {
        overrides.push(format!(
            "tools.{tool}.output_log_path={}",
            output_log_path.display()
        ));
        overrides.push(format!(
            "tools.{tool}.reference_audit_dir={}",
            reference_modified_dir.join(stage.to_string()).display()
        ));
        overrides.push(format!(
            "tools.{tool}.prompt_record_dir={}",
            prompts_dir.join(stage.to_string()).display()
        ));
        if let Some(root) = &program_run.test_corpus_root {
            overrides.push(format!("tools.{tool}.test_corpus_root={}", root.display()));
        }
        if let Some(m) = &opts.model {
            overrides.push(format!("tools.{tool}.model={m}"));
        }
        if let Some(m) = &opts.subagent_model {
            overrides.push(format!("tools.{tool}.subagent_model={m}"));
        }
        if let Some(effort) = &opts.effort {
            overrides.push(format!("tools.{tool}.effort={effort}"));
        }
    };
    // The suite is loaded on every run, whichever translator produces the
    // crate, so the output can re-emit it and stand on its own; only the
    // conform stage is given it as an input.
    if let Some(suite_root) = &program_run.suite_root {
        effective_overrides.push(format!(
            "tools.load_test_suite.input_path={}",
            suite_root.display()
        ));
        if let Some(kind) = opts.test_harness.suite_kind() {
            effective_overrides.push(format!("tools.load_test_suite.harness={kind}"));
        }
    }
    let tool_wishlist_override = |overrides: &mut Vec<String>, tool: &str| {
        if opts.tool_wishlist {
            overrides.push(format!("tools.{tool}.tool_wishlist=true"));
        }
    };
    if opts.has(Stage::Translate) {
        stage_overrides(
            &mut effective_overrides,
            "translate_agentic",
            Stage::Translate,
        );
        tool_wishlist_override(&mut effective_overrides, "translate_agentic");
        if opts.no_tab2rust {
            effective_overrides.push("tools.translate_agentic.tab2rust=false".to_owned());
        }
        if opts.safe_wrapper {
            effective_overrides.push("tools.translate_agentic.safe_wrapper=true".to_owned());
        }
    }
    if opts.has(Stage::Verify) {
        stage_overrides(
            &mut effective_overrides,
            "verify_fix_agentic",
            Stage::Verify,
        );
        tool_wishlist_override(&mut effective_overrides, "verify_fix_agentic");
        if opts.verify_harness == crate::cli::VerifyHarness::Gtest {
            effective_overrides.push("tools.verify_fix_agentic.verify_harness=gtest".to_owned());
        }
        if opts.no_fuzz {
            effective_overrides.push("tools.verify_fix_agentic.fuzz=false".to_owned());
        }
    }
    if opts.has(Stage::Quality) {
        stage_overrides(&mut effective_overrides, "quality_agentic", Stage::Quality);
    }
    if opts.has(Stage::Conform) {
        stage_overrides(&mut effective_overrides, "conform_agentic", Stage::Conform);
    }
    effective_overrides
}

/// Run all benchmarks for a single program
fn benchmark_single_program(
    program_run: &ProgramRun,
    output_root_dir: &Path,
    opts: &RunOptions,
) -> ProgramEvalStats {
    let stage_input = program_run.stage_input.as_deref();
    let test_harness = opts.test_harness;

    let program_name = program_run.name.clone();
    let test_case_dir = program_run.c_source_dir.clone();
    let mut result = ProgramEvalStats::new(&program_name);

    log::info!("Processing program: {}", program_name);
    log::info!("C source: {}", test_case_dir.display());
    match &program_run.suite_root {
        Some(suite) => log::info!("External test suite: {}", suite.display()),
        None => log::info!("External test suite: none"),
    }
    if let Some(snapshot) = stage_input {
        log::info!("Stage input (snapshot): {}", snapshot.display());
    }

    // Get program output directory
    let output_dir = output_root_dir.join(&program_name);
    log::info!("Output directory: {}", output_dir.display());

    // Parse JSON test vectors, when the suite has them. gtest-only test cases
    // define their test set in the suite instead.
    let test_vectors_dir = program_run
        .suite_root
        .as_ref()
        .map(|root| root.join("test_vectors"))
        .filter(|dir| dir.is_dir());
    let test_cases = match &test_vectors_dir {
        Some(dir) => match parse_test_vectors(dir) {
            Ok(vectors) => vectors,
            Err(e) => {
                result.error_message = Some(e.to_string());
                return result;
            }
        },
        None => Vec::new(),
    };

    result.total_tests = test_cases.len();

    // Log test case parsing success
    if !test_cases.is_empty() {
        log::info!("✅ Successfully parsed {} test case(s)", test_cases.len());
    }

    // Guard the output: a snapshot is only self-contained if nothing from an
    // earlier run survives in it. Materializing into a populated directory
    // leaves stale files behind, which then travel forward as if they were
    // this run's output.
    if let Err(e) = prepare_output_dir(&output_dir, opts.force) {
        result.error_message = Some(e.to_string());
        log::error!("{e}");
        return result;
    }

    // The agents' reports (PLAN.md, VERIFY.md, ...) stay in the crate. The framework's own
    // records live under the snapshot's meta directory.
    std::fs::create_dir_all(stage_manifest::meta_dir(&output_dir)).ok();
    let effective_overrides = pipeline_overrides(program_run, output_root_dir, &output_dir, opts);

    // Run the stage pipeline (translate/verify/quality/conform, or the non-agentic
    // translators), starting from the C source or the snapshot.
    let translation_result =
        translate_c_directory_to_rust_project(program_run, &output_dir, &effective_overrides, opts);

    result.translation_success = translation_result.translation_success;
    result.rust_build_success = translation_result.build_success;

    if translation_result.translation_success {
        log::info!("✅ Translation completed successfully!");
    } else {
        let error = format!(
            "Failed to translate C project: {:?}",
            translation_result.build_error
        );
        result.error_message = Some(error.clone());
        log::info!("❌ Translation failed");
        return result;
    }

    // The output program directory now holds a materialized CargoPackage plus
    // its reference inputs: stamp it as a resumable snapshot. This is the
    // framework's one output format, so it applies to the non-agentic
    // translators too — their results are gradeable and stage-resumable on the
    // same terms (a one-shot translation can be handed to the verify stage).
    // Build failure does not gate it either: a snapshot whose build is broken
    // is exactly the kind a verify run should be able to pick up.
    write_stage_manifest(&output_dir, program_run, opts, &translation_result);

    if translation_result.build_success {
        log::info!("✅ Rust build completed successfully!");
    } else {
        let error = format!(
            "Failed to build Rust project: {:?}",
            translation_result.build_error
        );
        result.error_message = Some(error.clone());
        log::info!("❌ Rust build failed");
        return result;
    }

    // Validation harness selection. The suite graded against is the one the
    // snapshot now carries under .harvest/suite/ — the same content the tools
    // saw, re-emitted from the IR, so grading never depends on the bench
    // directory still being in place.
    let graded_suite_root = stage_manifest::suite_dir(&output_dir);
    if let Err(e) = default_config::select_graded_default(&output_dir) {
        let error = format!("Failed to select the default configuration: {e}");
        log::error!("{error}");
        result.rust_build_success = false;
        result.error_message = Some(error);
        return result;
    }
    let validation = match select_validation_harness(test_harness, &graded_suite_root) {
        Ok(v) => v,
        Err(error) => {
            log::error!("{}", error);
            result.error_message = Some(error);
            return result;
        }
    };
    let timeout = opts.timeout.unwrap_or(validation.default_timeout());
    let (test_results, error_messages) = match validation {
        ValidationHarness::Gtest { suite_dir } => {
            let grade = harness::gtest::run_gtest_validation(&suite_dir, &output_dir, timeout);
            result.exports = grade.exports;
            match grade.tests {
                Ok(r) => {
                    // gtest defines its own test set; the vector count no longer applies.
                    result.total_tests = r.0.len();
                    r
                }
                Err(e) => {
                    let error_msg = format!("GoogleTest validation failed: {}", e);
                    log::error!("{}", error_msg);
                    result.error_message = Some(error_msg);
                    return result;
                }
            }
        }
        ValidationHarness::Library => {
            match harness::library::run_library_validation(
                &program_name,
                &graded_suite_root,
                &output_dir,
                &test_cases,
                timeout,
            ) {
                Ok(r) => r,
                Err(e) => {
                    let error_msg = format!("Library validation failed: {}", e);
                    log::error!("{}", error_msg);
                    result.error_message = Some(error_msg);
                    return result;
                }
            }
        }
        ValidationHarness::Binary => match run_test_validation(
            &output_dir,
            &graded_suite_root.join("test_vectors"),
            &test_cases,
            timeout,
        ) {
            Ok(r) => r,
            Err(e) => {
                let error_msg = format!("Executable validation failed: {}", e);
                log::error!("{}", error_msg);
                result.error_message = Some(error_msg);
                return result;
            }
        },
    };

    result.passed_tests = test_results
        .iter()
        .filter(|t| t.passed && !t.skipped)
        .count();
    result.skipped_tests = test_results.iter().filter(|t| t.skipped).count();
    result.test_results = test_results;

    // Print summary for this example
    log::info!("\nResults for {}:", program_name);
    log::info!(
        "  Translation: {}",
        status_emoji(result.translation_success)
    );
    log::info!("  Rust Build: {}", status_emoji(result.rust_build_success));
    log::info!(
        "  Tests: {}/{} passed ({} skipped, {:.1}%)",
        result.passed_tests,
        result.evaluated_tests(),
        result.skipped_tests,
        result.success_rate()
    );

    // Write error messages to results.err in the snapshot's meta directory
    if !error_messages.is_empty() {
        let error_file_path = stage_manifest::meta_dir(&output_dir).join("results.err");
        if let Err(e) = write_error_file(&error_file_path, &error_messages) {
            log::info!("Warning: Failed to write error file: {}", e);
        }
    }

    result
}

/// A dry-run for each program: the stage of the run renders what its agent would receive
/// into the output directory of the program, and starts no agent. Nothing is graded, and no
/// stage manifest is written: the output is not a snapshot. Fails when a program could not be
/// rendered, after the other programs.
fn dry_run_all(
    program_runs: &[ProgramRun],
    output_root_dir: &Path,
    opts: &RunOptions,
) -> HarvestResult<()> {
    let mut failed = Vec::new();
    for program_run in program_runs {
        let output_dir = output_root_dir.join(&program_run.name);
        let rendered = prepare_output_dir(&output_dir, opts.force).and_then(|()| {
            let overrides = pipeline_overrides(program_run, output_root_dir, &output_dir, opts);
            let config = pipeline_config(program_run, &output_dir, &overrides, opts);
            let ir = transpile(config.into())?;
            let dry_run = ir.get_by_representation::<agent_runner::DryRun>().next();
            let (_, dry_run) = dry_run.ok_or("the stage did not return its dry-run")?;
            Ok(dry_run.to_string())
        });
        match rendered {
            Ok(dry_run) => log::info!("{}: {dry_run}", program_run.name),
            Err(e) => {
                log::error!("The dry-run of {} failed: {e}", program_run.name);
                failed.push(program_run.name.as_str());
            }
        }
    }
    if failed.is_empty() {
        Ok(())
    } else {
        Err(format!("the dry-run failed for: {}", failed.join(", ")).into())
    }
}

fn main() -> HarvestResult<()> {
    set_user_only_umask();
    let args = Args::parse();
    // Check the arguments before anything is created on disk: an invalid command leaves no
    // output directory and no output.log behind.
    args.validate_stages(&args.stages())?;
    harvest_translate::cli::check_no_dry_run_key(&args.config)?;

    // `--test` grades INPUT_DIR in place, so its log goes there.
    let log_root = match args.test {
        Some(_) => &args.input_dir,
        None => args
            .output_dir
            .as_ref()
            .expect("clap requires OUTPUT_DIR unless --test is used"),
    };
    ensure_output_directory(log_root)?;
    // Guard the output root before `output.log` is created in it. `--test`
    // re-grades an existing output in place by design, so it is exempt. The
    // program directories inside are guarded again, one by one, in
    // `prepare_output_dir`, which is where `--force` erases.
    let reusing_root = match args.test {
        Some(_) => false,
        None => guard_occupied(log_root, args.force)?,
    };
    let log_file = open_output_log(&log_root.join("output.log"))?;
    TeeLogger::init(log::LevelFilter::Info, log_file)?;
    log::info!("Harvest version: {}", get_version());
    if reusing_root {
        log::warn!(
            "--force: reusing populated output directory {}",
            log_root.display()
        );
    }
    run(args)
}

// Append-only
fn open_output_log(path: &Path) -> std::io::Result<File> {
    File::create(path)?;
    OpenOptions::new().append(true).open(path)
}

fn apply_regex_filter(
    program_dirs: &mut Vec<PathBuf>,
    pattern: &str,
    keep_matches: bool,
    label: &str,
) -> HarvestResult<()> {
    let regex =
        Regex::new(pattern).map_err(|e| format!("Invalid regex pattern '{}': {}", pattern, e))?;
    let mut removed_names = Vec::new();
    program_dirs.retain(|path| {
        let matches = path
            .file_name()
            .and_then(|name| name.to_str())
            .map(|name| regex.is_match(name))
            .unwrap_or(false);
        let keep = if keep_matches { matches } else { !matches };
        if !keep {
            if let Some(name) = path.file_name().and_then(|n| n.to_str()) {
                removed_names.push(name.to_string());
            }
        }
        keep
    });
    log::info!(
        "{} '{}' applied: {} programs remaining, {} removed",
        label,
        pattern,
        program_dirs.len(),
        removed_names.len(),
    );
    if !removed_names.is_empty() {
        let past_tense = match label {
            "Filter" => "Filtered",
            "Exclude" => "Excluded",
            _ => label,
        };
        log::info!("{}: {}", past_tense, removed_names.join(", "));
    }
    Ok(())
}

/// Recognizes a pipeline snapshot by its stage manifest. This is the only
/// marker that works for every role: a snapshot whose build failed never
/// reached grading, and one that was never graded carries no results — but
/// both carry their manifest, their C source, and their test suite, which is
/// all a resumed stage or a re-grade needs.
fn is_translated_program_dir(path: &Path) -> bool {
    stage_manifest::is_snapshot(path)
}

fn translated_program_dirs(path: &Path) -> HarvestResult<Vec<PathBuf>> {
    if is_translated_program_dir(path) {
        return Ok(vec![path.to_path_buf()]);
    }
    let mut dirs = Vec::new();
    for entry in std::fs::read_dir(path)? {
        let path = entry?.path();
        if path.is_dir() && is_translated_program_dir(&path) {
            dirs.push(path);
        }
    }
    dirs.sort();
    Ok(dirs)
}

/// Writes the run's code quality summary CSV; a failure is logged, as quality never changes a
/// run's outcome.
fn write_quality_csv(path: &Path, reports: &QualityReports) {
    match quality::write_summary_csv(path, reports) {
        Ok(()) => log::info!("  Quality summary: {}", path.display()),
        Err(e) => log::warn!("  Failed to write {}: {e}", path.display()),
    }
}

fn test_existing_program(
    program_dir: &Path,
    timeout: Option<u64>,
    test_harness: TestHarness,
) -> ProgramEvalStats {
    let program_name = program_dir
        .file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .to_string();
    let mut result = ProgramEvalStats::new(&program_name);
    result.translation_success = true;

    log::info!("Testing translated program: {}", program_name);
    log::info!("Program directory: {}", program_dir.display());

    // Everything graded against comes from the snapshot's own suite.
    let suite_root = stage_manifest::suite_dir(program_dir);
    let gtest_available = matches!(
        load_test_suite::detect_kind(&suite_root, None),
        Ok(full_source::TestSuiteKind::Gtest)
    );

    // gtest-only programs need no JSON vectors: the suite defines the test set.
    let test_vectors_dir = suite_root.join("test_vectors");
    let test_cases = if test_vectors_dir.is_dir() {
        match parse_test_vectors(&test_vectors_dir) {
            Ok(vectors) => vectors,
            Err(e) => {
                result.error_message = Some(e.to_string());
                return result;
            }
        }
    } else if gtest_available {
        Vec::new()
    } else {
        result.error_message = Some(format!(
            "Snapshot {} carries no external test suite under {}",
            program_dir.display(),
            suite_root.display()
        ));
        return result;
    };
    result.total_tests = test_cases.len();

    if let Err(e) = default_config::select_graded_default(program_dir) {
        let error = format!("Failed to select the default configuration: {e}");
        log::error!("{error}");
        result.error_message = Some(error);
        return result;
    }
    let validation = match select_validation_harness(test_harness, &suite_root) {
        Ok(v) => v,
        Err(error) => {
            result.error_message = Some(error);
            return result;
        }
    };
    let timeout = timeout.unwrap_or(validation.default_timeout());
    let (test_results, error_messages) = if let ValidationHarness::Gtest { suite_dir } = &validation
    {
        let grade = harness::gtest::run_gtest_validation(suite_dir, program_dir, timeout);
        result.exports = grade.exports;
        match grade.tests {
            Ok(r) => {
                result.rust_build_success = true;
                // gtest defines its own test set; the vector count no longer applies.
                result.total_tests = r.0.len();
                r
            }
            Err(e) => {
                result.rust_build_success = false;
                result.error_message = Some(format!("GoogleTest validation failed: {e}"));
                return result;
            }
        }
    } else if matches!(validation, ValidationHarness::Library) {
        match harness::library::run_library_validation(
            &program_name,
            &suite_root,
            program_dir,
            &test_cases,
            timeout,
        ) {
            Ok(r) => {
                result.rust_build_success = true;
                r
            }
            Err(e) => {
                result.rust_build_success = false;
                result.error_message = Some(format!("Library validation failed: {e}"));
                return result;
            }
        }
    } else {
        match run_test_validation(program_dir, &test_vectors_dir, &test_cases, timeout) {
            Ok(r) => {
                result.rust_build_success = true;
                r
            }
            Err(e) => {
                result.rust_build_success = false;
                result.error_message = Some(format!("Executable validation failed: {e}"));
                return result;
            }
        }
    };

    result.passed_tests = test_results
        .iter()
        .filter(|t| t.passed && !t.skipped)
        .count();
    result.skipped_tests = test_results.iter().filter(|t| t.skipped).count();
    result.test_results = test_results;

    if !error_messages.is_empty() {
        let error_file_path = stage_manifest::meta_dir(program_dir).join("results.err");
        if let Err(e) = write_error_file(&error_file_path, &error_messages) {
            log::info!("Warning: Failed to write error file: {}", e);
        }
    }

    result
}

/// The snapshots `--test` grades: `test_path` itself, or its snapshot
/// children, narrowed by `--filter` / `--exclude`.
fn test_program_dirs(
    test_path: &Path,
    filter: Option<&str>,
    exclude: Option<&str>,
) -> HarvestResult<Vec<PathBuf>> {
    validate_input_directory(test_path)?;
    let mut program_dirs = translated_program_dirs(test_path)?;
    if let Some(filter_pattern) = filter {
        apply_regex_filter(&mut program_dirs, filter_pattern, true, "Filter")?;
    }
    if let Some(exclude_pattern) = exclude {
        apply_regex_filter(&mut program_dirs, exclude_pattern, false, "Exclude")?;
    }
    log_found_programs(&program_dirs, test_path)?;
    Ok(program_dirs)
}

/// Resolves a program's inputs for a run that starts from a bench test case:
/// the C source is the bench `test_case/`, and the external suite (if any)
/// sits beside it in the bench program directory.
fn start_from_bench(bench_program_dir: &Path, name: String) -> HarvestResult<ProgramRun> {
    let (c_source_dir, _) = parse_benchmark_dir(bench_program_dir)?;
    let suite_root =
        load_test_suite::has_suite(bench_program_dir).then(|| bench_program_dir.to_path_buf());
    if suite_root.is_none() {
        log::warn!(
            "bench case {} ships no external test suite",
            bench_program_dir.display()
        );
    }
    Ok(ProgramRun {
        // The toolchain contract is derived from the corpus the bench case
        // lives in; recording it now is what lets a later run find it once the
        // C source has moved inside a snapshot.
        test_corpus_root: agent_runner::locate_test_corpus(&c_source_dir),
        c_source_dir,
        suite_root,
        stage_input: None,
        prior_runs: Vec::new(),
        bench_revision: harvest_core::utils::git_revision(bench_program_dir),
        bench_program: name.clone(),
        name,
    })
}

/// Resolves a program's inputs for a run that resumes from a snapshot. Every
/// input comes from the snapshot itself; the bench directory is not consulted,
/// and does not have to still exist. `--test-case` overrides the suite with a
/// bench directory's current one, for deliberately re-running against an
/// updated test suite.
fn resume_from(
    snapshot_dir: &Path,
    name: String,
    suite_override: Option<&Path>,
    baseline: Option<Profile>,
) -> HarvestResult<ProgramRun> {
    let manifest = StageManifest::read_from_dir(snapshot_dir).map_err(|e| {
        format!(
            "snapshot {} has no readable stage manifest ({e}); only outputs of a \
             stage-aware run can be resumed from",
            snapshot_dir.display()
        )
    })?;
    // The pipeline checks this too, for each program; here a wrong snapshot stops the run
    // before any stage starts.
    manifest
        .check_resume(baseline.unwrap_or_default())
        .map_err(|e| format!("snapshot {}: {e}", snapshot_dir.display()))?;
    if let (None, Some(origin)) = (baseline, manifest.translated_by()) {
        if origin.is_baseline() {
            log::warn!(
                "The {origin} baseline translated snapshot {}; this run continues it with the \
                 HARVEST pipeline",
                snapshot_dir.display()
            );
        }
    }
    let c_source_dir = stage_manifest::c_source_dir(snapshot_dir);
    if !c_source_dir.is_dir() {
        return Err(format!(
            "snapshot {} carries no C source at {}",
            snapshot_dir.display(),
            c_source_dir.display()
        )
        .into());
    }

    // Replacing the suite also replaces what `bench_revision` describes: it
    // records where the snapshot's reference material came from, so carrying
    // the origin's revision forward past a suite swap would misattribute the
    // tests this run was actually graded against.
    let mut bench_revision = manifest.bench_revision;
    let suite_root = match suite_override {
        Some(bench) => {
            let candidate = bench.join(&name);
            let chosen = if load_test_suite::has_suite(&candidate) {
                candidate
            } else if load_test_suite::has_suite(bench) {
                bench.to_path_buf()
            } else {
                return Err(format!(
                    "--test-case {} holds no external test suite (looked in it and in {:?})",
                    bench.display(),
                    name
                )
                .into());
            };
            log::info!(
                "Using the current suite from {} instead of the one {} carries",
                chosen.display(),
                snapshot_dir.display()
            );
            bench_revision = harvest_core::utils::git_revision(&chosen);
            Some(chosen)
        }
        None => {
            let carried = stage_manifest::suite_dir(snapshot_dir);
            load_test_suite::has_suite(&carried).then_some(carried)
        }
    };

    Ok(ProgramRun {
        name,
        c_source_dir,
        suite_root,
        stage_input: Some(snapshot_dir.to_path_buf()),
        prior_runs: manifest.runs,
        bench_program: manifest.bench_program,
        bench_revision,
        test_corpus_root: manifest.test_corpus_root,
    })
}

fn run(args: Args) -> HarvestResult<()> {
    log::info!("Running Benchmarks");

    let stages = args.stages();

    if let Some(parts) = &args.test {
        let test_path = &args.input_dir;
        log::info!("Test-only mode: {}", test_path.display());
        let program_dirs =
            test_program_dirs(test_path, args.filter.as_deref(), args.exclude.as_deref())?;
        let correctness = parts.contains(&TestPart::Correctness);
        let quality = parts.contains(&TestPart::Quality);
        let mut results = Vec::new();
        let mut quality_reports = Vec::new();
        for dir in &program_dirs {
            if correctness {
                results.push(test_existing_program(dir, args.timeout, args.test_harness));
            }
            if quality {
                let name = dir.file_name().unwrap_or_default().to_string_lossy();
                quality_reports.push((name.into_owned(), quality::grade_program(dir)));
            }
        }
        let csv_output_path = test_path.join("results.csv");
        if correctness {
            write_csv_results(&csv_output_path, &results)?;
            log_summary_stats(&SummaryStats::from_results(&results));
        }
        if quality {
            quality::log_summary(&quality::QualitySummary::from_reports(&quality_reports));
        }
        log::info!("\nOutput Files:");
        log::info!("  Tested translated projects: {}", test_path.display());
        if correctness {
            log::info!("  CSV results: {}", csv_output_path.display());
            log::info!("  Error logs: results.err files in each translated project directory");
        }
        // Grading a single snapshot needs no quality summary next to its crate.
        if quality && !stage_manifest::is_snapshot(test_path) {
            write_quality_csv(&test_path.join(quality::SUMMARY_CSV), &quality_reports);
        }
        log_failing_programs(&results);
        log::info!("\nTest-only processing complete.");
        return Ok(());
    }

    let input_dir = &args.input_dir;
    let output_dir = args
        .output_dir
        .as_ref()
        .expect("clap requires OUTPUT_DIR unless --test is used");

    validate_input_directory(input_dir)?;
    ensure_output_directory(output_dir)?;

    log::info!("Input directory: {}", input_dir.display());
    log::info!("Output directory: {}", output_dir.display());
    log::info!(
        "Using {} Translation",
        if args.modular {
            "Modular".to_owned()
        } else if !stages.is_empty() {
            format!(
                "Agentic ({}{}{})",
                stages
                    .iter()
                    .map(ToString::to_string)
                    .collect::<Vec<_>>()
                    .join(","),
                args.baseline
                    .map(|baseline| format!("; baseline {baseline}"))
                    .unwrap_or_default(),
                if args.dry_run { "; dry-run" } else { "" }
            )
        } else {
            "All-at-once".to_owned()
        }
    );

    // Build the per-program work list. INPUT_DIR is what the first stage
    // consumes: bench test cases for translate (and the non-agentic modes),
    // or a previous run's snapshot root when resuming from verify.
    let resume_from_snapshot = stages.first().is_some_and(|s| *s != Stage::Translate);
    let mut program_dirs = if resume_from_snapshot {
        translated_program_dirs(input_dir)?
    } else if input_dir.join("test_case").is_dir() {
        // The input itself is a single test case root: run just that. The
        // probe is structural on purpose — a full parse_benchmark_dir check
        // here would silently reinterpret a malformed test case as a corpus
        // root, and its subdirectories as programs. This way the real
        // contract error surfaces from start_from_bench instead.
        vec![input_dir.clone()]
    } else {
        collect_program_dirs(input_dir)?
    };

    if let Some(filter_pattern) = &args.filter {
        apply_regex_filter(&mut program_dirs, filter_pattern, true, "Filter")?;
    }

    if let Some(exclude_pattern) = &args.exclude {
        apply_regex_filter(&mut program_dirs, exclude_pattern, false, "Exclude")?;
    }

    log_found_programs(&program_dirs, input_dir)?;

    let mut program_runs: Vec<ProgramRun> = Vec::new();
    for dir in &program_dirs {
        let name = dir
            .file_name()
            .unwrap_or_default()
            .to_string_lossy()
            .to_string();
        program_runs.push(if resume_from_snapshot {
            resume_from(dir, name, args.test_case.as_deref(), args.baseline)?
        } else {
            start_from_bench(dir, name)?
        });
    }

    let opts = RunOptions {
        config_overrides: args.config.clone(),
        timeout: args.timeout,
        modular: args.modular,
        stages,
        agent: args.agent,
        model: args.model.clone(),
        // A sub-agent model equal to --model is no sub-agent model.
        subagent_model: args
            .subagent_model
            .clone()
            .filter(|sub| Some(sub) != args.model.as_ref()),
        effort: args.effort.clone(),
        baseline: args.baseline,
        no_teamclaude: args.no_teamclaude,
        test_harness: args.test_harness,
        verify_harness: args.verify_harness.unwrap_or_default(),
        no_tab2rust: args.no_tab2rust,
        safe_wrapper: args.safe_wrapper,
        no_fuzz: args.no_fuzz,
        tool_wishlist: args.tool_wishlist,
        force: args.force,
        dry_run: args.dry_run,
    };
    if opts.dry_run {
        if program_runs.is_empty() {
            return Err(format!(
                "nothing to render: {} holds no {}",
                input_dir.display(),
                if resume_from_snapshot {
                    "snapshot of an earlier run, which a stage after translate starts from"
                } else {
                    "bench test case"
                }
            )
            .into());
        }
        return dry_run_all(&program_runs, output_dir, &opts);
    }
    let (results, quality_reports) = run_all_benchmarks(&program_runs, output_dir, &opts)?;
    let csv_output_path = output_dir.join("results.csv");
    write_csv_results(&csv_output_path, &results)?;

    let summary_stats = SummaryStats::from_results(&results);
    log_summary_stats(&summary_stats);
    quality::log_summary(&quality::QualitySummary::from_reports(&quality_reports));

    log::info!("\nOutput Files:");
    log::info!("  Translated projects: {}", output_dir.display());
    log::info!("  CSV results: {}", csv_output_path.display());
    log::info!("  Error logs: results.err files in each translated project directory");
    write_quality_csv(&output_dir.join(quality::SUMMARY_CSV), &quality_reports);

    // Print examples with issues
    log_failing_programs(&results);

    log::info!(
        "\nProcessing complete! Check the CSV file and individual project directories for detailed results."
    );

    cleanup_benchmarks(&results, output_dir);

    Ok(())
}

fn status_emoji(success: bool) -> &'static str {
    match success {
        true => "✅",
        false => "❌",
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn suite(subdirs: &[&str]) -> tempfile::TempDir {
        let root = tempfile::tempdir().expect("create tempdir");
        for sub in subdirs {
            std::fs::create_dir_all(root.path().join(sub)).expect("create subdir");
        }
        root
    }

    #[test]
    fn auto_prefers_gtest_when_present() {
        let dir = suite(&["gtest_suite", "runner", "test_vectors"]);
        let v = select_validation_harness(TestHarness::Auto, dir.path()).unwrap();
        match v {
            ValidationHarness::Gtest { suite_dir } => {
                assert!(suite_dir.ends_with("gtest_suite"));
            }
            _ => panic!("expected gtest"),
        }
    }

    #[test]
    fn auto_without_gtest_follows_the_runner_dir() {
        let lib = suite(&["runner", "test_vectors"]);
        assert!(matches!(
            select_validation_harness(TestHarness::Auto, lib.path()).unwrap(),
            ValidationHarness::Library
        ));
        let bin = suite(&["test_vectors"]);
        assert!(matches!(
            select_validation_harness(TestHarness::Auto, bin.path()).unwrap(),
            ValidationHarness::Binary
        ));
    }

    #[test]
    fn forced_gtest_without_suite_is_an_error() {
        let dir = suite(&["runner", "test_vectors"]);
        let err = select_validation_harness(TestHarness::Gtest, dir.path()).unwrap_err();
        assert!(err.contains("gtest_suite"), "unexpected error: {err}");
    }

    #[test]
    fn explicit_lib_and_bin_override_gtest() {
        let dir = suite(&["gtest_suite", "runner", "test_vectors"]);
        assert!(matches!(
            select_validation_harness(TestHarness::Lib, dir.path()).unwrap(),
            ValidationHarness::Library
        ));
        assert!(matches!(
            select_validation_harness(TestHarness::Bin, dir.path()).unwrap(),
            ValidationHarness::Binary
        ));
    }

    #[test]
    fn output_log_keeps_lines_appended_through_another_handle() {
        use std::io::Write;
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("output.log");
        std::fs::write(&path, "stale\n").unwrap();
        let mut log = open_output_log(&path).unwrap();
        writeln!(log, "benchmark 1").unwrap();
        let mut runner = OpenOptions::new().append(true).open(&path).unwrap();
        writeln!(runner, "agent trace").unwrap();
        writeln!(log, "benchmark 2").unwrap();
        assert_eq!(
            std::fs::read_to_string(&path).unwrap(),
            "benchmark 1\nagent trace\nbenchmark 2\n"
        );
    }

    #[test]
    fn occupied_guard_passes_empty_dir_and_refuses_populated_without_force() {
        let dir = tempfile::tempdir().unwrap();
        assert!(!guard_occupied(dir.path(), false).unwrap());
        std::fs::write(dir.path().join("output.log"), "x").unwrap();
        let err = guard_occupied(dir.path(), false).unwrap_err().to_string();
        assert!(err.contains("--force"), "unexpected error: {err}");
        assert!(guard_occupied(dir.path(), true).unwrap());
        assert!(
            dir.path().join("output.log").exists(),
            "the guard itself never erases"
        );
    }

    #[test]
    fn program_dir_guard_refuses_populated_dir_and_erases_with_force() {
        let dir = tempfile::tempdir().unwrap();
        let prog = dir.path().join("lz4");
        std::fs::create_dir(&prog).unwrap();
        std::fs::write(prog.join("PLAN.md"), "x").unwrap();
        let err = prepare_output_dir(&prog, false).unwrap_err().to_string();
        assert!(err.contains("--force"), "unexpected error: {err}");
        assert!(prog.join("PLAN.md").exists());
        prepare_output_dir(&prog, true).unwrap();
        assert!(prog.exists() && !prog.join("PLAN.md").exists());
    }

    #[test]
    fn runner_dir_probe_matches_lib_suite_layout() {
        let dir = suite(&["runner"]);
        assert!(runner_dir_exists(dir.path()));
        assert!(!runner_dir_exists(&dir.path().join("nope")));
    }
}
