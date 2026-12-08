# Benchmark
The `benchmark` tool is our custom integration-testing and benchmarking utility.
It takes as input a directory of benchmark programs (using the format described below) and produces an output directory containing translated Rust code, debugging information, and summary statistics.  

### Command-line Interface
The command-line interface of `benchmark` is:
```
Usage: benchmark [OPTIONS] <INPUT_DIR> <OUTPUT_DIR>

Arguments:
  <INPUT_DIR>   Path to the directory containing example subdirectories (each with test_case/ and test_vectors/)
  <OUTPUT_DIR>  Path to the output directory for all translated Rust projects

Options:
  -c, --config <CONFIG>    Set a configuration value; format $NAME=$VALUE
      --timeout <TIMEOUT>  Timeout in seconds for each test (default: 120 for Test-Corpus test vectors; 10 for GoogleTest tests without a manifest.json budget)
      --filter <FILTER>    Filter benchmarks by regex pattern on directory names (keeps matching directories)
      --exclude <EXCLUDE>  Exclude benchmarks by regex pattern on directory names (removes matching directories)
  -h, --help               Print help
```

This interface should be fairly intuitive.
The most important detail is that `benchmark` inherits all translation settings (e.g., LLM model choice) from your existing `translate` configuration file.
Only the input and output directories are determined by the command-line arguments.
If you need to override a configuration value, you can use the `--config` flag, which behaves exactly the same way as in translate.

#### Using the `--filter` and `--exclude` options
The `--filter` option takes a regular expression pattern and only runs benchmarks whose directory names match the pattern.
The `--exclude` option takes a regular expression pattern and excludes benchmarks whose directory names match the pattern.

**Note:** The `--filter` and `--exclude` options are mutually exclusive and cannot be used together.

**Filter examples:**

```bash
# Run only library benchmarks (directories ending with _lib)
benchmark Test-Corpus/Public-Tests/B01_synthetic output/ --filter=".*_lib$"

# Run only benchmarks starting with B01
benchmark Test-Corpus/Public-Tests output/ --filter="^B01"

# Run only benchmarks containing "example" in the name
benchmark Test-Corpus/Public-Tests output/ --filter=".*example.*"
```

**Exclude examples:**

```bash
# Exclude library benchmarks (directories ending with _lib)
benchmark Test-Corpus/Public-Tests/B01_synthetic output/ --exclude=".*_lib$"

# Exclude benchmarks starting with test_
benchmark Test-Corpus/Public-Tests output/ --exclude="^test_"

# Exclude benchmarks containing "skip" in the name
benchmark Test-Corpus/Public-Tests output/ --exclude=".*skip.*"
```


### Input Format
The expected directory structure of the `INPUT_DIR` of `benchmark` is as follows:
```
.
├── 001_helloworld
│   ├── test_case
│   │   ├── <build files>
│   │   └── src
│   │       └── main.c
│   └── test_vectors
│       └── default
│           ├── test1.json
│           ├── ...
│           └── test3.json
├── 002_stdin_echo
└── ...
```
This mirrors the format used in the TRACTOR benchmark repository (e.g., `Test-Corpus/Public-Tests/B01_synthetic`). Each `test_vectors/<config>/` holds the vectors of one build configuration: `default` is built with `cargo build --release`, any other with the Cargo features of its `configuration.json`. When the program directory has a `CMakePresets.json`, its `test` preset is the `default` configuration: before grading, the benchmark replaces, in the crate's `default` features, the features of each option that the preset sets with the preset's value, and fails the build when the crate does not declare that feature. The translate and verify agents do not see the preset. The layout is mostly self-explanatory, but additional documentation can be found in the TRACTOR repository’s README.


### Output Format
The output directory structure of the `OUTPUT_DIR` of `benchmark` is as follows:
```
.
├── output.log
├── results.csv
├── quality.csv
├── 001_helloworld/
│   ├── Cargo.toml
│   └── src
│       └── main.rs
│   ├── c_src
│   │   └── main.c
│   ├── results.err
├── 002_stdin_echo/
└── ...
```

- `output.log`: The raw output log, which includes the model used, the token budget, and fine-grained results (every test's result, including expected vs actual output).  
- `results.csv`: Summary statistics for the run, like build success rate and test success rate. For a program with a GoogleTest suite, the columns `lib_c_exports`, `lib_rust_exports`, `lib_missing_exports` and `lib_extra_exports` compare the exported symbols of the Rust library with those of the C library, and the same columns with the prefix `bin_` compare the executables. The C side is the C source that the snapshot carries (`.harvest/c_src`), built with its own build files and their default settings. The executables are compared only when one of them exports a symbol. The columns are a report: no test result depends on them. The value is `n/a` where an artifact does not apply or was not measured. A crate that fails to build gives `n/a`; a crate that builds without a declared artifact counts every C symbol of that artifact as missing. Each program's `.harvest/exports.json` lists the missing and the extra symbols of each artifact.  
- `quality.csv`: Code-quality summary, one row per program: C and Rust code lines, unsafe operations (safety) and clippy lints / rustc warnings (clippy metrics), with rates per 1000 C code lines. Each program's full report is in its `.harvest/quality.json`, with the unsafe operations listed in `.harvest/unsafe_ops.tsv`. See "Code quality metrics" in the root README.  
- `Cargo.toml` and `src`: The translated rust code.   
- `c_src`: The original C source code, exactly copied from the input.  
- `results.err`: Error messages for any failing test cases.  
