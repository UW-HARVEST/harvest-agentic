//! Rust code lines of the files a crate compiles, counted by cloc: the same
//! program as the C code lines of the C source ([`harvest_bench::c_code_lines`]),
//! so the two sizes compare.

use super::MeasureError;
use std::collections::{BTreeSet, HashMap};
use std::path::Path;
use std::process::{Command, Stdio};

/// The program that counts.
const CLOC: &str = "cloc";

/// The Rust code lines of a list of files, as cloc reports them.
#[derive(Debug)]
pub struct RustCodeLines {
    /// The `code` value of the `SUM` entry of cloc's report.
    pub count: usize,
    /// The program that counted and its version, from the same report: for
    /// example `cloc 2.06`.
    pub counter: String,
    /// The `code` value of each file in the report. cloc counts a file
    /// whose content equals another's once, so such a duplicate is missing
    /// here; the values sum to `count`.
    pub by_file: HashMap<String, usize>,
}

/// Counts the code lines of `files`, paths relative to `dir`, with
///
/// ```text
/// cloc --quiet --json --by-file --include-lang=Rust --list-file=<list>
/// ```
///
/// run in `dir`; `list` is where the file list is written. The count is
/// taken from the report without any change. Needs `cloc` on the `PATH`.
pub fn count(
    dir: &Path,
    list: &Path,
    files: &BTreeSet<String>,
) -> Result<RustCodeLines, MeasureError> {
    let mut text = String::new();
    for file in files {
        text.push_str(file);
        text.push('\n');
    }
    std::fs::write(list, text).map_err(MeasureError::not_run("write the cloc file list"))?;
    let output = Command::new(CLOC)
        .args(["--quiet", "--json", "--by-file", "--include-lang=Rust"])
        .arg(format!("--list-file={}", list.display()))
        .current_dir(dir)
        .stdin(Stdio::null())
        .output()
        .map_err(MeasureError::not_run("run cloc"))?;
    if !output.status.success() {
        return Err(MeasureError::NotRun(format!(
            "cloc failed:\n{}",
            String::from_utf8_lossy(&output.stderr)
        )));
    }
    let report: serde_json::Value = serde_json::from_slice(&output.stdout)
        .map_err(MeasureError::not_run("read the report of cloc"))?;
    let (Some(count), Some(version), Some(entries)) = (
        report["SUM"]["code"].as_u64(),
        report["header"]["cloc_version"].as_str(),
        report.as_object(),
    ) else {
        return Err(MeasureError::NotRun(
            "the report of cloc has no SUM code count or no version".into(),
        ));
    };
    let by_file = entries
        .iter()
        .filter(|(key, _)| *key != "header" && *key != "SUM")
        .filter_map(|(file, entry)| Some((file.clone(), entry["code"].as_u64()? as usize)))
        .collect();
    Ok(RustCodeLines {
        count: count as usize,
        counter: format!("{CLOC} {version}"),
        by_file,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Runs the real cloc; does nothing on a machine without it.
    #[test]
    #[cfg_attr(miri, ignore)]
    fn cloc_counts_each_file_and_a_duplicate_once() {
        if Command::new(CLOC).arg("--version").output().is_err() {
            eprintln!("skipped: no {CLOC} on the PATH");
            return;
        }
        let dir = tempfile::tempdir().unwrap();
        std::fs::create_dir_all(dir.path().join("src/a")).unwrap();
        let lib = "// comment\n\nfn f() {}\nfn g() {} // tail\n";
        std::fs::write(dir.path().join("src/lib.rs"), lib).unwrap();
        std::fs::write(dir.path().join("src/a/copy.rs"), lib).unwrap();
        std::fs::write(dir.path().join("src/a/b.rs"), "/* c */\nfn h() {}\n").unwrap();
        std::fs::write(dir.path().join("src/unlisted.rs"), "fn i() {}\n").unwrap();
        let files = ["src/a/b.rs", "src/a/copy.rs", "src/lib.rs"]
            .map(str::to_owned)
            .into();
        let list = dir.path().join("files.txt");
        let counted = count(dir.path(), &list, &files).unwrap();
        assert_eq!(counted.count, 3);
        assert!(counted.counter.starts_with("cloc "), "{}", counted.counter);
        assert_eq!(counted.by_file["src/a/b.rs"], 1);
        assert_eq!(counted.by_file.len(), 2, "one of the two equal files");
        assert_eq!(counted.by_file.values().sum::<usize>(), counted.count);
    }
}
