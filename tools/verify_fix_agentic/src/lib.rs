//! Agentic verify-and-fix tool.
//!
//! After an initial translation, this tool materializes the [`CargoPackage`](full_source::CargoPackage)
//! into a fresh working directory alongside the original C source, then invokes an external agent.
//! The agent compiles and runs both the C and Rust implementations against generated test inputs,
//! compares their outputs, and iteratively fixes the Rust code until the two agree (or the agent
//! gives up). This is dynamic, execution-based verification, not a static or formal analysis.
//!
//! The profile of the run decides what the agent is given ([`Kit`]): the prompt files, the
//! test environment and the state file of the HARVEST pipeline, or what a baseline arm lists
//! (`baseline`). Everything else is the same for every profile.

use agent_runner::{
    AdditionalPrompt, AgentInvocation, AgentPhase, Arm, Baseline, CaseDir, PreparedAgent,
    RustToolchainContext,
};
use build_project_spec::ProjectSpec;
use full_source::{CargoPackage, RawSource};
use harvest_core::config::{AgentKind, Profile, ToolConfig, unknown_field_warning};
use harvest_core::tools::{RunContext, Tool};
use harvest_core::{Id, Representation};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use tracing::{info, warn};

mod baseline;

/// The state file of the main agent, which the framework writes into the workspace as
/// `VERIFY.md` before the agent starts: the format of a log entry. It holds no rules.
const VERIFY_MD: &str = include_str!("verify_md.md");

/// The prompt files of the stage, by their name in `inputs/prompts/verify/`: the main agent, the
/// rules of the verification, and the sub-agent roles.
const STAGE_FILES: [(&str, &str); 6] = [
    ("main.md", include_str!("../prompts/main.md")),
    (
        "verify_rules.md",
        include_str!("../prompts/verify_rules.md"),
    ),
    ("surface.md", include_str!("../prompts/surface.md")),
    ("tester.md", include_str!("../prompts/tester.md")),
    ("fixer.md", include_str!("../prompts/fixer.md")),
    ("reviewer.md", include_str!("../prompts/reviewer.md")),
];
/// The test method of the run: one file for each harness. `run.md` lists it for the main agent.
const METHOD_GTEST: (&str, &str) = (
    "method_gtest.md",
    include_str!("../prompts/method_gtest.md"),
);
const METHOD_LIBLOADING: (&str, &str) = (
    "method_libloading.md",
    include_str!("../prompts/method_libloading.md"),
);
/// The FuzzTest part of the gtest method, written only when fuzzing is enabled.
const FUZZTEST: (&str, &str) = ("fuzztest.md", include_str!("../prompts/fuzztest.md"));
/// The part of the main agent for a translation to the safe API wrapper design.
const SAFE_WRAPPER: (&str, &str) = (
    "safe_wrapper.md",
    include_str!("../prompts/safe_wrapper.md"),
);

/// The directory of the crate, relative to it, in which a translate stage with safe_wrapper
/// leaves its design files.
const SAFE_WRAPPER_DESIGN_DIR: &str = "scout/safe_wrapper";

/// Directory (inside the workspace) holding the gtest/fuzztest verification
/// environment. Materialized for the gtest harness and stripped before freeze.
const VERIFY_ENV_DIR: &str = "verify_env";

/// FuzzTest release tag whose `cmake/BuildDependencies.cmake` was built against
/// GoogleTest v1.17.0 (matching the pin in the template CMakeLists).
const FUZZTEST_GIT_TAG: &str = "2026-06-29";

// verify_env scaffold templates (materialized into workspace/verify_env/).
const VE_CMAKELISTS: &str = include_str!("verify_env_template/CMakeLists.txt");
const VE_TESTS_CC: &str = include_str!("verify_env_template/verification_tests.cc");
const VE_DIFF_H: &str = include_str!("verify_env_template/harvest_diff.h");
const VE_RUST_LIB_H: &str = include_str!("verify_env_template/rust_lib.h");
const VE_BUILD_SH: &str = include_str!("verify_env_template/build.sh");
const VE_BUILD_FUZZ_SH: &str = include_str!("verify_env_template/build_fuzz.sh");
const VE_RUN_FUZZ_SH: &str = include_str!("verify_env_template/run_fuzz.sh");
const VE_RUN_FUZZ_ALL_PY: &str = include_str!("verify_env_template/run_fuzz_all.py");
const VE_RUN_TESTS_SH: &str = include_str!("verify_env_template/run_tests.sh");
const VE_MEMORY_SCOPE_SH: &str = include_str!("verify_env_template/memory_scope.sh");
const VE_SHARED_BUILD_SH: &str = include_str!("verify_env_template/shared_build.sh");
const VE_TEST_FILE_PY: &str = include_str!("verify_env_template/test_file.py");
const VE_BUILD_COVERAGE_SH: &str = include_str!("verify_env_template/build_coverage.sh");
const VE_COVERAGE_REPORT_PY: &str = include_str!("verify_env_template/coverage_report.py");
const VE_IMPORT_C_BUILD_PY: &str = include_str!("verify_env_template/import_c_build.py");
const VE_README: &str = include_str!("verify_env_template/README.md");
const VE_README_FUZZ: &str = include_str!("verify_env_template/README_fuzz.md");

// Vendored FuzzTest reference docs (Apache-2.0), materialized under
// verify_env/docs/ only in fuzz mode for the agent to read on demand.
const VE_DOCS: &[(&str, &str)] = &[
    (
        "NOTICE.md",
        include_str!("verify_env_template/docs/NOTICE.md"),
    ),
    (
        "domains-reference.md",
        include_str!("verify_env_template/docs/domains-reference.md"),
    ),
    (
        "fuzz-test-macro.md",
        include_str!("verify_env_template/docs/fuzz-test-macro.md"),
    ),
    (
        "flags-reference.md",
        include_str!("verify_env_template/docs/flags-reference.md"),
    ),
    (
        "use-cases.md",
        include_str!("verify_env_template/docs/use-cases.md"),
    ),
];

pub struct VerifyFixAgentic;

impl Tool for VerifyFixAgentic {
    fn name(&self) -> &'static str {
        "verify_fix_agentic"
    }

    fn run(
        self: Box<Self>,
        context: RunContext,
        inputs: Vec<Id>,
    ) -> Result<Box<dyn Representation>, Box<dyn std::error::Error>> {
        let config: Config = context.config.tool()?;
        config.validate();

        let agent = context.config.agentic_agent;
        let cargo_package = context
            .ir_snapshot
            .get::<CargoPackage>(inputs[0])
            .ok_or("No CargoPackage representation found in IR")?;
        let kit = Kit::new(
            &config,
            context.config.profile,
            is_safe_wrapper(cargo_package),
        )?;
        let raw_source = context
            .ir_snapshot
            .get::<RawSource>(inputs[1])
            .ok_or("No RawSource representation found in IR")?;
        let project_spec = context
            .ir_snapshot
            .get::<ProjectSpec>(inputs[2])
            .ok_or("No ProjectSpec representation found in IR")?;

        // The agent works in case_dir/workspace/, the materialized CargoPackage. The C source is
        // this stage's oracle, a read-only input in case_dir/inputs/ (see agent_runner::CaseDir).
        let case = CaseDir::for_run(&context.config)?;
        let workspace = case.workspace();
        cargo_package.dir.materialize(&workspace)?;
        raw_source.dir.materialize(case.c_src())?;
        info!("Working directory: {}", workspace.display());

        let rust_toolchain_context = agent_runner::detect_rust_toolchain_context(
            &context.config.input,
            config.test_corpus_root.as_deref(),
        )?;
        let prepared = kit.prepare(
            &case,
            &config,
            agent,
            context.config.teamclaude,
            &rust_toolchain_context,
            project_spec.kind.driver_c_target(),
        )?;
        let reference_guard = case.lock_inputs()?;
        if let Some(dry_run) = prepared.run()? {
            return Ok(Box::new(dry_run));
        }
        info!("Verification complete");
        if matches!(kit, Kit::Harvest { .. }) && !workspace.join("VERIFY.md").exists() {
            warn!("The agent removed VERIFY.md, which the framework wrote");
        }

        // Keep the gtest/fuzztest verification environment in the frozen output (like the
        // libloading tests/ dir) so it is available for inspection, but strip its build directories
        // (build-*), which hold the fetched GoogleTest/FuzzTest/Abseil sources plus symlinks that
        // would otherwise bloat the output and break the symlink-free freeze.
        let verify_env_out = workspace.join(VERIFY_ENV_DIR);
        if verify_env_out.is_dir() {
            match strip_build_dirs(&verify_env_out) {
                Ok(n) if n > 0 => info!("Stripped {n} build dir(s) from verify_env/"),
                Ok(_) => {}
                Err(e) => warn!(
                    "Failed to strip build dirs from {}: {}",
                    verify_env_out.display(),
                    e
                ),
            }
        }
        let dir = case.freeze(&reference_guard, config.reference_audit_dir.as_deref())?;
        Ok(Box::new(CargoPackage { dir }))
    }
}

/// The kit of the stage: what it gives its agent.
enum Kit {
    /// The HARVEST pipeline.
    Harvest {
        /// The crate is a translation to the safe API wrapper design.
        safe_wrapper: bool,
        /// The prompt files that the options add for the main agent.
        additional: Vec<AdditionalPrompt>,
    },
    /// A baseline arm: what its module in `baseline` lists.
    Baseline(Baseline),
}

impl Kit {
    /// What the stage gives its agent in a run with `profile`, for a crate that is a
    /// translation to the safe API wrapper design or not (`safe_wrapper`). Fails for a baseline
    /// that has no verify stage, or when the config sets an option of the HARVEST pipeline.
    fn new(config: &Config, profile: Profile, safe_wrapper: bool) -> Result<Self, String> {
        match profile {
            Profile::Harvest => Ok(Kit::Harvest {
                safe_wrapper,
                additional: additional_prompts(config, safe_wrapper),
            }),
            Profile::Actor => {
                config.check_baseline(profile)?;
                Ok(Kit::Baseline(baseline::actor::stage()))
            }
            Profile::Vanilla | Profile::C2rust => {
                Err(format!("the {profile} baseline has no verify stage"))
            }
        }
    }

    /// Writes everything that the agent is given into `case`, which holds the crate and the C
    /// source, and returns the agent. It is ready to run when the inputs are locked. HARVEST:
    /// the gtest harness has its test environment in the workspace.
    fn prepare<'a>(
        &'a self,
        case: &'a CaseDir,
        config: &'a Config,
        agent: AgentKind,
        teamclaude: bool,
        rust_toolchain: &'a RustToolchainContext,
        driver_c_target: Option<&'a str>,
    ) -> Result<PreparedAgent<'a>, Box<dyn std::error::Error>> {
        let prepared = agent_runner::prepare_agent(AgentInvocation {
            phase: AgentPhase::Verify,
            agent,
            case,
            arm: match self {
                Kit::Harvest { additional, .. } => Arm::Harvest {
                    additional_prompts: additional,
                    stage_facts: &[],
                },
                Kit::Baseline(baseline) => Arm::Baseline(baseline),
            },
            driver_c_target,
            timeout_secs: config.timeout_secs,
            model: config.model.as_deref(),
            subagent_model: config.subagent_model.as_deref(),
            effort: &config.effort,
            teamclaude,
            extra_env: &config.env,
            output_log_path: config.output_log_path.as_deref(),
            prompt_record_dir: config.prompt_record_dir.as_deref(),
            rust_toolchain,
        })?;
        if let Kit::Harvest { safe_wrapper, .. } = self {
            if config.verify_harness == VerifyHarness::Gtest {
                materialize_verify_env(case, config.fuzz)?;
                info!(
                    "Materialized gtest verification environment (fuzz={})",
                    config.fuzz
                );
            }
            write_stage_files(case, *safe_wrapper)?;
        }
        Ok(prepared)
    }
}

/// Whether `package` is a translation to the safe API wrapper design: it has the design files.
/// The crate tells this in every run, also when the snapshot has no record of the configuration
/// of its translate stage.
fn is_safe_wrapper(package: &CargoPackage) -> bool {
    let files = package.dir.files_recursive();
    files
        .iter()
        .any(|(path, _)| path.starts_with(SAFE_WRAPPER_DESIGN_DIR))
}

/// The prompt files that the options of the run add for the main agent: the method files, the
/// part for a translation to the safe API wrapper design (`safe_wrapper`), and the tool wishlist
/// when it is on. `agent_runner` writes them and lists them in `run.md`. The harness selects the
/// method, and fuzzing adds its part to the gtest one.
fn additional_prompts(config: &Config, safe_wrapper: bool) -> Vec<AdditionalPrompt> {
    let stage = AgentPhase::Verify.prompt_dir();
    let method = "method prompt file: how you build, write and run the tests";
    let mut files = Vec::new();
    if safe_wrapper {
        files.push((SAFE_WRAPPER, "the design that the crate follows"));
    }
    match config.verify_harness {
        VerifyHarness::Gtest => {
            files.push((METHOD_GTEST, method));
            if config.fuzz {
                files.push((
                    FUZZTEST,
                    "method prompt file: property tests and their campaigns",
                ));
            }
        }
        VerifyHarness::Libloading => files.push((METHOD_LIBLOADING, method)),
    }
    let mut files: Vec<AdditionalPrompt> = files
        .into_iter()
        .map(|((name, text), purpose)| AdditionalPrompt {
            path: format!("{stage}/{name}"),
            purpose,
            text,
        })
        .collect();
    files.extend(config.tool_wishlist.then(agent_runner::tool_wishlist));
    files
}

/// Writes the files of a HARVEST stage. Into `inputs/prompts/verify/`: the prompt
/// files of the stage. Into `inputs/prompts/translate/`: the files of the translate stage for a
/// translator, which translates the code that the crate lacks, in the mode of the crate
/// (`safe_wrapper`). Into `inputs/prompts/`: the file on missing code. Into the workspace:
/// `VERIFY.md`, the state file of the main agent. A log that an earlier verification left in
/// the crate stays: the agent continues it.
fn write_stage_files(case: &CaseDir, safe_wrapper: bool) -> std::io::Result<()> {
    case.write_prompts(AgentPhase::Verify.prompt_dir(), &STAGE_FILES)?;
    case.write_prompts(
        AgentPhase::Translate.prompt_dir(),
        &translate_agentic::translator_files(safe_wrapper),
    )?;
    case.write_prompts("", &[agent_runner::COMPLETENESS_FILE])?;
    let state = case.workspace().join("VERIFY.md");
    if !state.exists() {
        fs::write(state, VERIFY_MD)?;
    }
    Ok(())
}

/// Materializes the gtest/fuzztest verification environment into
/// `workspace/verify_env/`, filling the CMake template for the requested mode
/// (`import_c_build.py` takes the C build settings from the C project's own CMake build).
/// The CMake variable `HARVEST_C_SRC` names the C source, by default `inputs/c_src` of the
/// checkout. The scripts build in `verify_env/build-*`, which the freeze strips.
fn materialize_verify_env(case: &CaseDir, fuzz: bool) -> Result<(), Box<dyn std::error::Error>> {
    let env_dir = case.workspace().join(VERIFY_ENV_DIR);
    fs::create_dir_all(&env_dir)?;

    let (declare, makeavail, setup_flags, test_link) = if fuzz {
        (
            format!(
                "FetchContent_Declare(\n  fuzztest\n  GIT_REPOSITORY https://github.com/google/fuzztest.git\n  GIT_TAG        {FUZZTEST_GIT_TAG}\n)\n# FUZZTEST_FUZZING_MODE (set by build_fuzz.sh) selects the instrumentation below. FuzzTest\n# itself builds without it: in fuzzing mode its own CMake would add AddressSanitizer.\nset(HARVEST_FUZZING_MODE \"${{FUZZTEST_FUZZING_MODE}}\")\nset(FUZZTEST_FUZZING_MODE OFF)\n"
            ),
            " fuzztest".to_string(),
            "\n# Coverage instrumentation for coverage-guided fuzzing, set AFTER the frameworks are\n# configured, so gtest/fuzztest/abseil are not instrumented, only what follows. These are\n# the flags of FuzzTest's fuzztest_setup_fuzzing_flags() without its optional\n# AddressSanitizer: a sanitizer on the C reference reports C-side errors and changes C\n# results (allocation sizes, time, memory), and neither is a Rust divergence. The macro's\n# FUZZING_BUILD_MODE_UNSAFE_FOR_PRODUCTION is left out too: libraries use it to skip\n# checks (checksums, magic numbers), and the Rust must match the production C.\nif(HARVEST_FUZZING_MODE)\n  set(HARVEST_FUZZING_FLAGS \"-g -UNDEBUG -fsanitize-coverage=inline-8bit-counters -fsanitize-coverage=trace-cmp\")\n  string(APPEND CMAKE_C_FLAGS \" ${HARVEST_FUZZING_FLAGS}\")\n  string(APPEND CMAKE_CXX_FLAGS \" ${HARVEST_FUZZING_FLAGS}\")\nendif()\n".to_string(),
            "link_fuzztest(verification_tests)".to_string(),
        )
    } else {
        (
            String::new(),
            String::new(),
            String::new(),
            "target_link_libraries(verification_tests PRIVATE GTest::gtest_main)".to_string(),
        )
    };

    let cmakelists = VE_CMAKELISTS
        .replace("{FUZZTEST_DECLARE}", &declare)
        .replace("{FUZZTEST_MAKEAVAIL}", &makeavail)
        .replace("{FUZZTEST_SETUP_FLAGS}", &setup_flags)
        .replace("{TEST_LINK}", &test_link);

    // (file name, content, executable)
    let mut files: Vec<(&str, &str, bool)> = vec![
        ("CMakeLists.txt", &cmakelists, false),
        ("verification_tests.cc", VE_TESTS_CC, false),
        ("harvest_diff.h", VE_DIFF_H, false),
        ("rust_lib.h", VE_RUST_LIB_H, false),
        ("README.md", VE_README, false),
        ("build.sh", VE_BUILD_SH, true),
        ("test_file.py", VE_TEST_FILE_PY, true),
        ("build_coverage.sh", VE_BUILD_COVERAGE_SH, true),
        ("coverage_report.py", VE_COVERAGE_REPORT_PY, true),
        ("run_tests.sh", VE_RUN_TESTS_SH, true),
        ("memory_scope.sh", VE_MEMORY_SCOPE_SH, false),
        ("shared_build.sh", VE_SHARED_BUILD_SH, false),
        ("import_c_build.py", VE_IMPORT_C_BUILD_PY, true),
    ];
    if fuzz {
        files.push(("README_fuzz.md", VE_README_FUZZ, false));
        files.push(("build_fuzz.sh", VE_BUILD_FUZZ_SH, true));
        files.push(("run_fuzz.sh", VE_RUN_FUZZ_SH, true));
        files.push(("run_fuzz_all.py", VE_RUN_FUZZ_ALL_PY, true));
    }
    for (name, text, executable) in files {
        if executable {
            write_script(&env_dir.join(name), text)?;
        } else {
            fs::write(env_dir.join(name), text)?;
        }
    }
    if fuzz {
        // Vendored FuzzTest reference docs for on-demand reading (fuzz only).
        let docs_dir = env_dir.join("docs");
        fs::create_dir_all(&docs_dir)?;
        for (name, contents) in VE_DOCS {
            fs::write(docs_dir.join(name), contents)?;
        }
    }
    Ok(())
}

/// Removes build output directories (`build-*`, e.g. build-test/build-fuzz) from
/// a verify_env directory so only the agent's source survives the freeze. These
/// hold fetched GoogleTest/FuzzTest/Abseil sources and symlinks. Returns the
/// number of build directories removed.
fn strip_build_dirs(env_dir: &Path) -> Result<usize, Box<dyn std::error::Error>> {
    let mut removed = 0;
    for entry in fs::read_dir(env_dir)? {
        let entry = entry?;
        if !entry.file_type()?.is_dir() {
            continue;
        }
        if entry.file_name().to_string_lossy().starts_with("build-") {
            fs::remove_dir_all(entry.path())?;
            removed += 1;
        }
    }
    Ok(removed)
}

/// Writes a shell script and marks it executable on Unix.
fn write_script(path: &Path, contents: &str) -> Result<(), Box<dyn std::error::Error>> {
    fs::write(path, contents)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mut perms = fs::metadata(path)?.permissions();
        perms.set_mode(0o755);
        fs::set_permissions(path, perms)?;
    }
    Ok(())
}

/// Comparison mechanism the verification prompt describes.
#[derive(Debug, Deserialize, Serialize, Default, PartialEq, Eq, Clone, Copy)]
#[serde(rename_all = "lowercase")]
pub enum VerifyHarness {
    /// C++ GoogleTest environment with the C reference linked in and the Rust
    /// translation loaded via `dlopen`.
    #[default]
    Gtest,
    /// dlopen the C `.so` from a Rust integration test (the original method).
    Libloading,
}

/// Tool-specific configuration, read from `[tools.verify_fix_agentic]` in the HARVEST config.
#[derive(Debug, Deserialize, Serialize)]
pub struct Config {
    /// Agent timeout in seconds.
    #[serde(default = "default_timeout_secs")]
    pub timeout_secs: u64,

    /// Agent model to use. If absent, no --model flag is passed and the CLI uses its default.
    /// Claude accepts short aliases ("sonnet", "opus", "haiku") or full model IDs.
    /// OpenCode expects provider/model format.
    pub model: Option<String>,

    /// Default model of the sub-agents that the main agent dispatches, in the
    /// same format as `model`. If absent, the sub-agents use the main model.
    pub subagent_model: Option<String>,

    /// Reasoning effort of the main agent and of every sub-agent: `low`, `medium`, `high`,
    /// `xhigh` or `max`. On Claude Code it replaces the effort in the settings of the user. On
    /// OpenCode it selects the variant of each model with this level, else the nearest higher
    /// one, else the nearest lower one.
    #[serde(default = "agent_runner::default_effort")]
    pub effort: String,

    /// Which comparison mechanism the verification prompt describes.
    #[serde(default)]
    pub verify_harness: VerifyHarness,

    /// When `verify_harness = gtest`, also describe FuzzTest as an
    /// available capability and ship its scaffolding. On by default; set
    /// `fuzz = false` to verify with plain GoogleTest only.
    /// No effect under the libloading harness.
    #[serde(default = "default_fuzz")]
    pub fuzz: bool,

    /// Experimental: ask the agent to record the analysis tools it wanted in
    /// `tool_wishlist.json`. Off by default; the benchmark flag `--tool-wishlist` turns it on.
    #[serde(default)]
    pub tool_wishlist: bool,

    /// Extra environment variables to inject into the agent process.
    /// Useful for CCR provider API keys, proxy settings, etc.
    /// Defined as a TOML table under `[tools.verify_fix_agentic.env]`.
    #[serde(default, skip_serializing)]
    pub env: HashMap<String, String>,

    /// Destination path for the benchmark's output.log file.
    /// Injected by the benchmark at runtime so the agent's full trace
    /// (JSON stream) is appended to the same log file as benchmark messages.
    pub output_log_path: Option<PathBuf>,

    /// Directory that records the read-only inputs the agent changed, one file each
    /// (`.harvest/reference_modified/<stage>/`). Injected by the benchmark.
    pub reference_audit_dir: Option<PathBuf>,

    /// Directory that keeps what the agents of this stage are given: the prompt of the main agent,
    /// a copy of the prompt files, and the list of everything else
    /// (`.harvest/prompts/<stage>/`). Injected by the benchmark.
    pub prompt_record_dir: Option<PathBuf>,

    /// The Test-Corpus / cando2 checkout defining the Rust toolchain contract.
    /// Injected from the stage manifest when resuming from a snapshot, whose
    /// C source no longer sits inside the corpus.
    pub test_corpus_root: Option<PathBuf>,

    #[serde(flatten)]
    unknown: HashMap<String, serde_json::Value>,
}

fn default_timeout_secs() -> u64 {
    agent_runner::DEFAULT_AGENT_TIMEOUT_SECS
}

fn default_fuzz() -> bool {
    true
}

impl ToolConfig for Config {
    const KEY: &'static str = "verify_fix_agentic";
}

impl Config {
    fn validate(&self) {
        unknown_field_warning(&format!("tools.{}", Self::KEY), &self.unknown);
    }

    /// Refuses, for a baseline, each option of the HARVEST pipeline that is not at its default:
    /// a baseline has no choice of a test harness, no FuzzTest and no tool wishlist.
    /// `agent_runner` refuses a sub-agent model.
    fn check_baseline(&self, profile: Profile) -> Result<(), String> {
        let options = [
            (
                self.verify_harness != VerifyHarness::default(),
                "verify_harness",
            ),
            (!self.fuzz, "fuzz = false"),
            (self.tool_wishlist, "tool_wishlist = true"),
        ];
        match options.into_iter().find(|(set, _)| *set) {
            Some((_, option)) => Err(format!(
                "tools.{}: {option} is an option of the HARVEST pipeline: the {profile} baseline \
                 does not take it",
                Self::KEY
            )),
            None => Ok(()),
        }
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use agent_runner::prompt_check::Received;

    // Exercise the Linux runner with small shell stand-ins, without FuzzTest,
    // Python, a systemd user manager, or large allocations. Miri cannot spawn.
    #[cfg(all(target_os = "linux", not(miri)))]
    mod fuzz_runner {
        use super::*;
        use std::process::Command;

        fn fixture() -> tempfile::TempDir {
            let tmp = tempfile::Builder::new()
                .prefix("fuzz runner ")
                .tempdir()
                .unwrap();
            let root = tmp.path();
            fs::create_dir(root.join("build-fuzz")).unwrap();
            fs::create_dir(root.join("bin")).unwrap();
            write_script(&root.join("run_fuzz.sh"), VE_RUN_FUZZ_SH).unwrap();
            fs::write(root.join("memory_scope.sh"), VE_MEMORY_SCOPE_SH).unwrap();
            // Records its arguments and the file-size limit it runs under, in the 512-byte blocks
            // of sh.
            write_script(
                &root.join("build-fuzz/verification_tests"),
                r#"#!/bin/sh
printf '%s\n' "$@" > "$OBSERVED"
ulimit -f > "$OBSERVED_LIMIT"
exit "$FAKE_EXIT"
"#,
            )
            .unwrap();
            write_script(
                &root.join("bin/systemd-run"),
                r#"#!/bin/sh
printf '%s\n' "$@" > "$SCOPE_ARGS"
exit 86
"#,
            )
            .unwrap();
            tmp
        }

        fn command(root: &Path) -> Command {
            let mut cmd = Command::new("timeout");
            cmd.args(["--kill-after=1s", "10s", "bash"])
                .arg(root.join("run_fuzz.sh"))
                .arg("Suite.Property")
                .current_dir(root);
            for (key, _) in std::env::vars_os() {
                if key.to_string_lossy().starts_with("FUZZ_") {
                    cmd.env_remove(key);
                }
            }
            let mut paths = vec![root.join("bin")];
            paths.extend(std::env::split_paths(&std::env::var_os("PATH").unwrap()));
            cmd.env("PATH", std::env::join_paths(paths).unwrap())
                .env("OBSERVED", root.join("observed"))
                .env("OBSERVED_LIMIT", root.join("observed_limit"))
                .env("SCOPE_ARGS", root.join("scope_args"))
                .env("FAKE_EXIT", "0")
                .env("FUZZ_HARD_LIMIT_MB", "0");
            cmd
        }

        #[test]
        fn budgets_use_runner_defaults_and_environment_overrides() {
            let tmp = fixture();
            let root = tmp.path();
            let output = command(root).output().unwrap();
            assert!(output.status.success(), "{output:?}");
            assert_eq!(
                fs::read_to_string(root.join("observed")).unwrap(),
                "--fuzz=Suite.Property\n--fuzz_for=120s\n--rss_limit_mb=2048\n--time_limit_per_input=10s\n"
            );
            assert_eq!(
                fs::read_to_string(root.join("observed_limit")).unwrap(),
                "4194304\n"
            );

            fs::write(
                root.join("run_fuzz.sh"),
                VE_RUN_FUZZ_SH.replace(":-2048", ":-1024"),
            )
            .unwrap();
            assert!(command(root).output().unwrap().status.success());
            assert!(
                fs::read_to_string(root.join("observed"))
                    .unwrap()
                    .contains("--rss_limit_mb=1024\n")
            );

            let output = command(root)
                .env("FUZZ_RSS_LIMIT_MB", "512")
                .env("FUZZ_DURATION_SECONDS", "30")
                .env("FUZZ_INPUT_TIMEOUT_SECONDS", "2")
                .env("FUZZ_FILE_LIMIT_MB", "8")
                .output()
                .unwrap();
            assert!(output.status.success(), "{output:?}");
            assert_eq!(
                fs::read_to_string(root.join("observed")).unwrap(),
                "--fuzz=Suite.Property\n--fuzz_for=30s\n--rss_limit_mb=512\n--time_limit_per_input=2s\n"
            );
            assert_eq!(
                fs::read_to_string(root.join("observed_limit")).unwrap(),
                "16384\n"
            );
        }

        #[test]
        fn failure_exit_code_survives_logging() {
            let tmp = fixture();
            let output = command(tmp.path()).env("FAKE_EXIT", "42").output().unwrap();
            assert_eq!(output.status.code(), Some(42), "{output:?}");
            let artifacts = fs::read_dir(tmp.path().join("fuzz-artifacts"))
                .unwrap()
                .next()
                .unwrap()
                .unwrap()
                .path();
            assert_eq!(
                fs::read_to_string(artifacts.join("exit_status")).unwrap(),
                "42\n"
            );
            assert!(String::from_utf8_lossy(&output.stderr).contains("incomplete"));
        }

        #[test]
        fn invalid_configuration_never_starts_binary() {
            let tmp = fixture();
            for (name, value) in [
                ("FUZZ_RSS_LIMIT_MB", "0"),
                ("FUZZ_RSS_LIMIT_MB", "-1"),
                ("FUZZ_RSS_LIMIT_MB", "99999999999999999"),
                ("FUZZ_DURATION_SECONDS", "inf"),
                ("FUZZ_INPUT_TIMEOUT_SECONDS", "0"),
                ("FUZZ_FILE_LIMIT_MB", "0"),
                ("FUZZ_HARD_LIMIT_MB", "2048"),
            ] {
                let output = command(tmp.path()).env(name, value).output().unwrap();
                assert_eq!(output.status.code(), Some(2), "{name}={value}: {output:?}");
                assert!(!tmp.path().join("observed").exists());
            }
            let output = command(tmp.path())
                .arg("--rss_limit_mb=0")
                .output()
                .unwrap();
            assert_eq!(output.status.code(), Some(2));
            assert!(!tmp.path().join("observed").exists());
        }

        #[test]
        fn cgroup_failure_never_falls_back() {
            let tmp = fixture();
            let output = command(tmp.path())
                .env_remove("FUZZ_HARD_LIMIT_MB")
                .output()
                .unwrap();
            assert_eq!(output.status.code(), Some(86), "{output:?}");
            assert!(!tmp.path().join("observed").exists());
            let args = fs::read_to_string(tmp.path().join("scope_args")).unwrap();
            for expected in [
                "MemoryMax=3072M",
                "MemorySwapMax=0",
                "--kill-after=5s",
                "150s",
            ] {
                assert!(
                    args.lines().any(|arg| arg == expected),
                    "missing {expected}: {args}"
                );
            }
        }
    }

    // Same approach for the unit-test runner: shell stand-ins for the test
    // binary and systemd-run, no real cgroup and no large allocations.
    #[cfg(all(target_os = "linux", not(miri)))]
    mod test_runner {
        use super::*;
        use std::process::Command;

        fn fixture() -> tempfile::TempDir {
            let tmp = tempfile::Builder::new()
                .prefix("test runner ")
                .tempdir()
                .unwrap();
            let root = tmp.path();
            fs::create_dir(root.join("build-test")).unwrap();
            fs::create_dir(root.join("bin")).unwrap();
            write_script(&root.join("run_tests.sh"), VE_RUN_TESTS_SH).unwrap();
            fs::write(root.join("memory_scope.sh"), VE_MEMORY_SCOPE_SH).unwrap();
            // Records its arguments, and the address-space limit (KiB) and the file-size limit
            // (512-byte blocks of sh) it runs under.
            write_script(
                &root.join("build-test/verification_tests"),
                r#"#!/bin/sh
printf '%s\n' "$@" > "$OBSERVED"
{ ulimit -v; ulimit -f; } > "$OBSERVED_LIMIT"
exit "$FAKE_EXIT"
"#,
            )
            .unwrap();
            write_script(
                &root.join("bin/systemd-run"),
                r#"#!/bin/sh
printf '%s\n' "$@" > "$SCOPE_ARGS"
exit 86
"#,
            )
            .unwrap();
            tmp
        }

        fn command(root: &Path) -> Command {
            let mut cmd = Command::new("timeout");
            cmd.args(["--kill-after=1s", "10s", "bash"])
                .arg(root.join("run_tests.sh"))
                .current_dir(root);
            for (key, _) in std::env::vars_os() {
                if key.to_string_lossy().starts_with("TEST_") {
                    cmd.env_remove(key);
                }
            }
            let mut paths = vec![root.join("bin")];
            paths.extend(std::env::split_paths(&std::env::var_os("PATH").unwrap()));
            cmd.env("PATH", std::env::join_paths(paths).unwrap())
                .env("OBSERVED", root.join("observed"))
                .env("OBSERVED_LIMIT", root.join("observed_limit"))
                .env("SCOPE_ARGS", root.join("scope_args"))
                .env("FAKE_EXIT", "0")
                .env("TEST_HARD_LIMIT_MB", "0");
            cmd
        }

        #[test]
        fn passes_arguments_and_applies_process_limits() {
            let tmp = fixture();
            let root = tmp.path();
            let output = command(root)
                .args(["--gtest_filter=Suite.*", "--gtest_brief=1"])
                .output()
                .unwrap();
            assert!(output.status.success(), "{output:?}");
            assert_eq!(
                fs::read_to_string(root.join("observed")).unwrap(),
                "--gtest_filter=Suite.*\n--gtest_brief=1\n"
            );
            assert_eq!(
                fs::read_to_string(root.join("observed_limit")).unwrap(),
                "2097152\n4194304\n"
            );

            // An override applies, and the test binary's exit code passes through.
            let output = command(root)
                .env("TEST_AS_LIMIT_MB", "512")
                .env("TEST_FILE_LIMIT_MB", "8")
                .env("FAKE_EXIT", "42")
                .output()
                .unwrap();
            assert_eq!(output.status.code(), Some(42), "{output:?}");
            assert_eq!(
                fs::read_to_string(root.join("observed_limit")).unwrap(),
                "524288\n16384\n"
            );
        }

        #[test]
        fn invalid_configuration_never_starts_binary() {
            let tmp = fixture();
            for (name, value) in [
                // The cgroup limit must stay above the per-process limit.
                ("TEST_HARD_LIMIT_MB", "2048"),
                ("TEST_FILE_LIMIT_MB", "0"),
            ] {
                let output = command(tmp.path()).env(name, value).output().unwrap();
                assert_eq!(output.status.code(), Some(2), "{name}={value}: {output:?}");
                assert!(!tmp.path().join("observed").exists());
            }
        }

        #[test]
        fn cgroup_failure_never_falls_back() {
            let tmp = fixture();
            let output = command(tmp.path())
                .env_remove("TEST_HARD_LIMIT_MB")
                .output()
                .unwrap();
            assert_eq!(output.status.code(), Some(86), "{output:?}");
            assert!(!tmp.path().join("observed").exists());
            let args = fs::read_to_string(tmp.path().join("scope_args")).unwrap();
            for expected in [
                "MemoryMax=3072M",
                "MemorySwapMax=0",
                "--kill-after=5s",
                "600s",
            ] {
                assert!(
                    args.lines().any(|arg| arg == expected),
                    "missing {expected}: {args}"
                );
            }
        }
    }

    // The two tests below call `materialize_verify_env`, which marks build.sh
    // executable. Miri has no shim for `chmod` — an unsupported foreign call, not
    // an isolation error, so `-Zmiri-disable-isolation` does not help. Skipped
    // under Miri only; the normal `cargo test` run still covers them.
    #[test]
    #[cfg_attr(
        miri,
        ignore = "materialize_verify_env chmods build.sh; Miri has no chmod shim"
    )]
    fn gtest_only_cmake_has_no_fuzztest() {
        let case = CaseDir::new().unwrap();
        let workspace = &case.workspace();
        materialize_verify_env(&case, false).unwrap();
        let cml = fs::read_to_string(workspace.join("verify_env/CMakeLists.txt")).unwrap();
        // The C build settings come from the C project's own build.
        assert!(cml.contains("import_c_build.py"));
        assert!(workspace.join("verify_env/import_c_build.py").exists());
        // The C source is inputs/c_src of the checkout, a default that -DHARVEST_C_SRC replaces.
        assert!(cml.contains(
            "set(HARVEST_C_SRC \"${CMAKE_CURRENT_SOURCE_DIR}/../inputs/c_src\" CACHE PATH"
        ));
        assert!(cml.contains("GTest::gtest_main"));
        // GoogleTest's main() must win over a main() in the C sources.
        assert!(cml.find("GTest::gtest_main").unwrap() < cml.find("PRIVATE c_under_test").unwrap());
        assert!(!cml.to_ascii_lowercase().contains("fuzz"));
        assert!(!workspace.join("verify_env/build_fuzz.sh").exists());
        assert!(!workspace.join("verify_env/run_fuzz.sh").exists());
        assert!(workspace.join("verify_env/run_tests.sh").exists());
        assert!(workspace.join("verify_env/memory_scope.sh").exists());
        assert!(workspace.join("verify_env/test_file.py").exists());
        assert!(cml.contains("set(CMAKE_EXPORT_COMPILE_COMMANDS ON)"));
        // Inspect every delivered file, not only CMake: comments and README
        // text must not reveal the optional mechanism to the control agent.
        for entry in fs::read_dir(workspace.join("verify_env")).unwrap() {
            let path = entry.unwrap().path();
            assert!(path.is_file(), "unexpected scaffold directory: {path:?}");
            assert!(!path.file_name().unwrap().to_string_lossy().contains("fuzz"));
            let text = fs::read_to_string(&path).unwrap().to_ascii_lowercase();
            for hint in ["fuzz", "coverage-guided", "property-based"] {
                assert!(!text.contains(hint), "{path:?} reveals {hint}");
            }
        }
        case.finish();
    }

    // Escape hatch for the manual integration check: when VE_OUT is set,
    // materialize a real verify_env there (fuzz per VE_FUZZ=1) so it can be
    // built and run by hand. Ignored in normal test runs.
    #[test]
    #[ignore]
    fn materialize_to_ve_out() {
        // VE_OUT holds the C source in c_src/. The test copies it into a new case_dir, writes
        // verify_env/ in its workspace and keeps the case_dir: its path goes to stderr.
        let out = std::path::PathBuf::from(std::env::var("VE_OUT").unwrap());
        let fuzz = std::env::var("VE_FUZZ").ok().as_deref() == Some("1");
        let case = CaseDir::new().unwrap();
        harvest_core::cargo_utils::copy_directory_recursive(&out.join("c_src"), &case.c_src())
            .unwrap();
        materialize_verify_env(&case, fuzz).unwrap();
        drop(case); // not finished: kept
    }

    #[test]
    fn strip_build_dirs_keeps_source() {
        let tmp = tempfile::tempdir().unwrap();
        let env = tmp.path().join("verify_env");
        fs::create_dir_all(env.join("build-test/_deps")).unwrap();
        fs::create_dir_all(env.join("build-fuzz")).unwrap();
        fs::create_dir_all(env.join("fuzz-artifacts/example/reproducers")).unwrap();
        fs::write(
            env.join("fuzz-artifacts/example/reproducers/input"),
            "repro",
        )
        .unwrap();
        fs::write(env.join("verification_tests.cc"), "// test").unwrap();
        fs::write(env.join("CMakeLists.txt"), "# cmake").unwrap();
        fs::write(env.join("build-test/_deps/junk.o"), "junk").unwrap();

        let removed = strip_build_dirs(&env).unwrap();
        assert_eq!(removed, 2, "both build-* dirs should be removed");
        assert!(env.join("verification_tests.cc").exists());
        assert!(env.join("CMakeLists.txt").exists());
        assert!(!env.join("build-test").exists());
        assert!(!env.join("build-fuzz").exists());
        assert!(
            env.join("fuzz-artifacts/example/reproducers/input")
                .exists()
        );
    }

    #[test]
    #[cfg_attr(
        miri,
        ignore = "materialize_verify_env chmods build.sh; Miri has no chmod shim"
    )]
    fn fuzz_cmake_wires_fuzztest() {
        let case = CaseDir::new().unwrap();
        let workspace = &case.workspace();
        materialize_verify_env(&case, true).unwrap();
        let cml = fs::read_to_string(workspace.join("verify_env/CMakeLists.txt")).unwrap();
        assert!(cml.contains("link_fuzztest(verification_tests)"));
        // Coverage instrumentation of the C reference and the tests, without AddressSanitizer
        // (also not in FuzzTest itself, which builds outside fuzzing mode).
        assert!(cml.contains("-fsanitize-coverage=inline-8bit-counters"));
        assert!(cml.contains("set(FUZZTEST_FUZZING_MODE OFF)"));
        assert!(!cml.contains("fsanitize=address"));
        assert!(
            !cml.lines()
                .any(|line| line.trim() == "fuzztest_setup_fuzzing_flags()")
        );
        assert!(!cml.contains("-DFUZZING_BUILD_MODE_UNSAFE_FOR_PRODUCTION"));
        assert!(cml.contains(FUZZTEST_GIT_TAG));
        assert!(!cml.contains("GTest::gtest_main"));
        assert!(workspace.join("verify_env/build_fuzz.sh").exists());
        assert!(workspace.join("verify_env/run_fuzz.sh").exists());
        assert!(workspace.join("verify_env/run_fuzz_all.py").exists());
        assert!(workspace.join("verify_env/run_tests.sh").exists());
        assert!(workspace.join("verify_env/memory_scope.sh").exists());
        case.finish();
    }

    fn config(json: serde_json::Value) -> Config {
        serde_json::from_value(json).unwrap()
    }

    /// The crate of the earlier stage in the workspace of [`prepared_stage`], by its paths in
    /// the run directory.
    pub(crate) const CRATE: [&str; 2] = ["workspace/Cargo.toml", "workspace/src/lib.rs"];

    /// Prepares the stage of a run with `profile` and the tool config `config`, with the code
    /// of the tool, in a new case directory with a small crate ([`CRATE`]) and a small C
    /// source. Runs `check` on the case directory, and returns what the agent receives.
    pub(crate) fn prepared_stage(
        profile: Profile,
        agent: AgentKind,
        config: &Config,
        check: impl Fn(&CaseDir),
    ) -> Received {
        let kit = Kit::new(config, profile, false).unwrap();
        received_from(&kit, agent, config, check)
    }

    /// What the agent receives from the stage of `kit`, as [`prepared_stage`] prepares it.
    fn received_from(
        kit: &Kit,
        agent: AgentKind,
        config: &Config,
        check: impl Fn(&CaseDir),
    ) -> Received {
        let case = CaseDir::new().unwrap();
        fs::create_dir_all(case.c_src()).unwrap();
        fs::write(case.c_src().join("toy.c"), "int toy;\n").unwrap();
        for file in CRATE {
            let path = case.root().join(file);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, "# the crate of the earlier stage\n").unwrap();
        }
        let toolchain = RustToolchainContext::for_version("1.99.0");
        let prepared = kit
            .prepare(&case, config, agent, true, &toolchain, None)
            .unwrap();
        let guard = case.lock_inputs().unwrap();
        let received = prepared.received().unwrap();
        check(&case);
        drop((prepared, guard));
        case.finish();
        received
    }

    /// Runs `check` on a case directory that holds the files of a HARVEST run with `config`, as
    /// the tool writes them for a crate that is a translation to the safe API wrapper design or
    /// not (`safe_wrapper`).
    fn with_stage_files(config: &Config, safe_wrapper: bool, check: impl Fn(&CaseDir)) {
        let kit = Kit::new(config, Profile::Harvest, safe_wrapper).unwrap();
        received_from(&kit, AgentKind::Claude, config, check);
    }

    /// The files that the reader of `entry` must read, without `entry`.
    fn must_read(files: &agent_runner::prompt_check::PromptFiles, entry: &str) -> Vec<String> {
        agent_runner::prompt_check::must_read(files, entry)
            .into_iter()
            .filter(|file| file != entry)
            .collect()
    }

    #[test]
    #[cfg_attr(miri, ignore)]
    fn prompt_files_are_consistent_for_every_method() {
        for (harness, fuzz, safe_wrapper, method) in [
            (
                "gtest",
                true,
                false,
                &["method_gtest.md", "fuzztest.md"][..],
            ),
            ("gtest", true, true, &["method_gtest.md", "fuzztest.md"][..]),
            ("gtest", false, false, &["method_gtest.md"][..]),
            ("libloading", false, false, &["method_libloading.md"][..]),
            ("libloading", false, true, &["method_libloading.md"][..]),
        ] {
            let config = config(serde_json::json!({
                "verify_harness": harness, "fuzz": fuzz, "tool_wishlist": true,
            }));
            with_stage_files(&config, safe_wrapper, |case| {
                let inputs = case.inputs();
                assert_eq!(
                    agent_runner::prompt_check::problems(&inputs).unwrap(),
                    [""; 0],
                    "{harness} fuzz={fuzz} safe_wrapper={safe_wrapper}"
                );
                let files = agent_runner::prompt_check::load(&inputs).unwrap();
                // The part for a translation to the safe API wrapper design is there only for
                // such a crate, and run.md lists it. Without it, no file has a word of the
                // design.
                let part = "verify/safe_wrapper.md";
                assert_eq!(files.contains_key(part), safe_wrapper);
                assert_eq!(
                    files["run.md"].contains(&format!("`inputs/prompts/{part}`: ")),
                    safe_wrapper
                );
                for (name, text) in files.iter().filter(|_| !safe_wrapper) {
                    let text = text.to_ascii_lowercase();
                    for word in ["safe_wrapper", "safe api", "wrapper", "design.md"] {
                        assert!(!text.contains(word), "{name} reveals {word}");
                    }
                }
                // A translator reads the files of the translate stage, in the mode of the
                // crate.
                for (name, text) in translate_agentic::translator_files(safe_wrapper) {
                    assert_eq!(files[&format!("translate/{name}")], text, "{name}");
                }
                assert_eq!(
                    files.contains_key("translate/safe_wrapper_designer.md"),
                    safe_wrapper
                );
                // Only the method files of this run are there, and run.md lists each of them
                // under the name that main.md uses for them.
                for name in ["method_gtest.md", "method_libloading.md", "fuzztest.md"] {
                    let on = method.contains(&name);
                    assert_eq!(files.contains_key(&format!("verify/{name}")), on, "{name}");
                    let listed = files["run.md"].contains(&format!(
                        "`inputs/prompts/verify/{name}`: method prompt file"
                    ));
                    assert_eq!(listed, on, "{name}");
                }
                assert!(files["verify/main.md"].contains("<every method prompt file of this run>"));
            });
        }
    }

    #[test]
    #[cfg_attr(miri, ignore)]
    fn each_reader_must_read_the_files_of_its_rules() {
        with_stage_files(&config(serde_json::json!({})), false, |case| {
            let files = agent_runner::prompt_check::load(&case.inputs()).unwrap();
            let subagent = [
                "anti_cheating.md",
                "common.md",
                "environment.md",
                "git_subagent.md",
                "output_spec.md",
                "run.md",
                "runtime.md",
                "subagent.md",
                "verify/verify_rules.md",
            ];
            assert_eq!(
                must_read(&files, "verify/main.md"),
                [
                    "anti_cheating.md",
                    "cargo_features.md",
                    "common.md",
                    "environment.md",
                    "git_main.md",
                    "main_agent.md",
                    "output_spec.md",
                    "resources.md",
                    "run.md",
                    "runtime.md",
                    "verify/verify_rules.md"
                ]
            );
            assert_eq!(must_read(&files, "verify/surface.md"), subagent);
            assert_eq!(must_read(&files, "verify/reviewer.md"), subagent);
            assert_eq!(must_read(&files, "verify/tester.md"), subagent);
            let mut fixer = [&subagent[..], &["cargo_features.md"]].concat();
            fixer.sort();
            assert_eq!(must_read(&files, "verify/fixer.md"), fixer);
            // A role file names every file itself: a sub-agent does not follow a chain.
            for role in [
                "verify/surface.md",
                "verify/tester.md",
                "verify/fixer.md",
                "verify/reviewer.md",
                "translate/translator.md",
            ] {
                let not_listed = agent_runner::prompt_check::not_listed(&files, role);
                assert_eq!(not_listed, [""; 0], "{role}");
            }
            // The generic boundaries have one copy, which the main agent and the method files name.
            let boundaries = "generic boundaries of `inputs/prompts/verify/verify_rules.md`";
            assert!(files["verify/verify_rules.md"].contains("## Generic boundaries"));
            assert!(files["verify/main.md"].contains(boundaries));
            assert!(files["verify/method_gtest.md"].contains("generic boundaries of"));
            assert!(METHOD_LIBLOADING.1.contains("generic boundaries of"));
            // The method files add to a role: they name no files to read first.
            for part in ["verify/method_gtest.md", "verify/fuzztest.md"] {
                assert_eq!(must_read(&files, part), [""; 0], "{part}");
            }
            // The main prompt names the role files.
            for role in [
                "verify/surface.md",
                "verify/tester.md",
                "verify/fixer.md",
                "verify/reviewer.md",
                "translate/translator.md",
            ] {
                assert!(
                    files["verify/main.md"].contains(&format!("inputs/prompts/{role}")),
                    "{role}"
                );
            }
        });
    }

    #[test]
    #[cfg_attr(miri, ignore)]
    fn state_file_holds_state_and_no_rules() {
        with_stage_files(&config(serde_json::json!({})), false, |case| {
            let text = fs::read_to_string(case.workspace().join("VERIFY.md")).unwrap();
            assert!(text.contains("## Hypothesis log") && text.contains("### H<N>:"));
            assert!(!text.contains("Invariants") && !text.contains("inputs/prompts"));
        });
        // A log of an earlier verification stays.
        let case = CaseDir::new().unwrap();
        let path = case.workspace().join("VERIFY.md");
        fs::write(&path, "earlier log").unwrap();
        write_stage_files(&case, false).unwrap();
        assert_eq!(fs::read_to_string(&path).unwrap(), "earlier log");
        case.finish();
    }

    #[test]
    fn a_baseline_refuses_the_options_of_the_harvest_pipeline() {
        let kit =
            |profile, json: serde_json::Value| Kit::new(&config(json), profile, false).map(|_| ());
        for (option, named) in [
            (
                serde_json::json!({"verify_harness": "libloading"}),
                "verify_harness",
            ),
            (serde_json::json!({"fuzz": false}), "fuzz = false"),
            (
                serde_json::json!({"tool_wishlist": true}),
                "tool_wishlist = true",
            ),
        ] {
            kit(Profile::Harvest, option.clone()).unwrap();
            assert_eq!(
                kit(Profile::Actor, option).unwrap_err(),
                format!(
                    "tools.verify_fix_agentic: {named} is an option of the HARVEST pipeline: the \
                     actor baseline does not take it"
                )
            );
        }
        // The default harness, as the benchmark gives it, is not a choice.
        let default = serde_json::json!({"verify_harness": "gtest"});
        kit(Profile::Actor, default).unwrap();
        for profile in [Profile::Vanilla, Profile::C2rust] {
            assert_eq!(
                kit(profile, serde_json::json!({})).unwrap_err(),
                format!("the {profile} baseline has no verify stage")
            );
        }
    }

    #[test]
    #[cfg_attr(miri, ignore)]
    fn the_design_files_of_the_crate_tell_its_mode() {
        let package = |files: &[&str]| {
            let dir = tempfile::tempdir().unwrap();
            for file in files {
                let path = dir.path().join(file);
                fs::create_dir_all(path.parent().unwrap()).unwrap();
                fs::write(path, "").unwrap();
            }
            let read_dir = fs::read_dir(dir.path()).unwrap();
            let (dir, _, _) = harvest_core::fs::RawDir::populate_from(read_dir).unwrap();
            CargoPackage { dir }
        };
        assert!(!is_safe_wrapper(&package(&[
            "src/lib.rs",
            "scout/REPORT_1.md"
        ])));
        assert!(is_safe_wrapper(&package(&[
            "src/lib.rs",
            "scout/safe_wrapper/DESIGN_all.md"
        ])));
    }

    #[test]
    fn main_prompt_only_names_the_prompt_file_of_the_stage() {
        let prompt = agent_runner::main_prompt(AgentPhase::Verify);
        assert_eq!(prompt.lines().count(), 2);
        assert!(prompt.contains("inputs/prompts/verify/main.md"));
    }

    #[test]
    fn tool_wishlist_is_off_by_default() {
        assert!(!config(serde_json::json!({})).tool_wishlist);
    }

    #[test]
    fn fuzz_is_enabled_by_default() {
        let config = config(serde_json::json!({}));
        assert!(config.fuzz);
        let files = additional_prompts(&config, false);
        assert!(files.iter().any(|file| file.text.contains("FuzzTest")));
    }

    #[test]
    #[cfg_attr(miri, ignore)]
    fn disabled_fuzz_is_not_disclosed_to_the_agents() {
        for (harness, safe_wrapper) in [("gtest", false), ("gtest", true), ("libloading", false)] {
            let config = config(serde_json::json!({"fuzz": false, "verify_harness": harness}));
            with_stage_files(&config, safe_wrapper, |case| {
                let mut texts = agent_runner::prompt_check::load(&case.inputs()).unwrap();
                texts.insert("VERIFY.md".to_owned(), VERIFY_MD.to_owned());
                for (name, text) in texts {
                    let text = text.to_ascii_lowercase();
                    for hint in ["fuzz", "coverage-guided", "property-based"] {
                        assert!(!text.contains(hint), "{harness}: {name} reveals {hint}");
                    }
                }
            });
        }
    }
}
