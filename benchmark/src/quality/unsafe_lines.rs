//! Unsafe code lines: the code lines inside `unsafe { … }` blocks and the
//! bodies of `unsafe fn`s, the size that work on C-to-Rust translation
//! commonly reports ("Unsafe Lines of Code" of C2SaferRust, IEEE TSE 2026,
//! section IV). It exists to compare with those numbers; the safety metric
//! of this module is the number of unsafe operations ([`super::safety`]).
//!
//! What counts:
//! * a block or body reaches from its opening to its closing brace, both
//!   lines included; the rest of a function's signature is not in its body;
//! * a line counts when it holds code: blank lines, comments and doc comments
//!   do not count, also inside a block;
//! * a line counts once, however many blocks and bodies contain it, and a
//!   file counts once, however many targets compile it;
//! * everything inside a block or body counts, nested safe functions
//!   included.
//!
//! What the other uses of the keyword do:
//! * `unsafe impl`, `unsafe trait` and `unsafe extern { … }` are not blocks
//!   of code, so they count nothing themselves; an `unsafe fn` with a body
//!   inside an `impl` or a `trait` counts like any other;
//! * an `unsafe fn` without a body (a declaration) and an `unsafe fn(…)`
//!   pointer type count nothing, and neither does `#[unsafe(…)]`;
//! * in a macro, the lines are counted where they are written, once: an
//!   `unsafe` block in a `macro_rules!` body counts in the definition, not at
//!   the calls, and a block in the arguments of a call counts there.
//!
//! The count is lexical, on the tokens of the file, so comments and strings
//! that contain the keyword do not matter. C2SaferRust's own tool computes
//! something larger than its definition: it adds up the line spans of all
//! blocks and `unsafe fn` items, so blank lines, comments and signatures
//! count, and a block inside an `unsafe fn` counts twice.

use super::code_lines::RustCodeLines;
use super::source::AnalyzedFile;
use super::strip::opens_block;
use super::MeasureError;
use proc_macro2::{Delimiter, TokenStream, TokenTree};
use std::collections::BTreeSet;

/// The unsafe code lines of the package's compiled `files`.
///
/// The count is a part of `code_lines`, cloc's count of the same files. The
/// two read a file differently in rare cases (cloc knows no strings, so it
/// takes a `/*` in one for a comment, and it counts a file that equals
/// another as 0), so no file contributes more than cloc's count for it.
pub fn total(files: &[AnalyzedFile], code_lines: &RustCodeLines) -> Result<usize, MeasureError> {
    files
        .iter()
        .map(|f| {
            let lines = f
                .unsafe_lines
                .as_ref()
                .map_err(|e| MeasureError::NotRun(format!("{} does not lex: {e}", f.rel_path)))?;
            let of_file = code_lines.by_file.get(&f.rel_path).copied().unwrap_or(0);
            Ok((*lines).min(of_file))
        })
        .sum()
}

/// The number of unsafe code lines in `text`, given the tokens it lexes to.
pub fn count(text: &str, tokens: TokenStream) -> usize {
    let mut lines = BTreeSet::new();
    mark(tokens, false, &mut lines);
    // A string literal can span blank lines.
    text.lines()
        .enumerate()
        .filter(|(i, line)| lines.contains(&(i + 1)) && !line.trim().is_empty())
        .count()
}

/// Adds to `lines` the 1-based lines of the tokens of `stream` that lie in an
/// unsafe block or body; all of them when the stream is `inside` one.
fn mark(stream: TokenStream, inside: bool, lines: &mut BTreeSet<usize>) {
    let tts: Vec<TokenTree> = stream.into_iter().collect();
    let bodies: BTreeSet<usize> = (0..tts.len())
        .filter_map(|i| unsafe_body(&tts, i))
        .collect();
    let mut i = 0;
    while let Some(tt) = tts.get(i) {
        if is_doc_comment(tt) {
            // `#[doc = …]`, or `#![doc = …]` for an inner comment.
            let inner = matches!(tts.get(i + 1), Some(TokenTree::Punct(p)) if p.as_char() == '!');
            i += if inner { 3 } else { 2 };
            continue;
        }
        let inside = inside || bodies.contains(&i);
        match tt {
            TokenTree::Group(g) => {
                if inside {
                    lines.insert(g.span_open().start().line);
                    lines.insert(g.span_close().end().line);
                }
                mark(g.stream(), inside, lines);
            }
            _ if inside => lines.extend(tt.span().start().line..=tt.span().end().line),
            _ => {}
        }
        i += 1;
    }
}

/// When `tts[i]` is the `unsafe` of a block or of a function with a body, the
/// index of the brace group that is the block or the body.
fn unsafe_body(tts: &[TokenTree], i: usize) -> Option<usize> {
    let is_ident =
        |i: usize, name: &str| matches!(tts.get(i), Some(TokenTree::Ident(id)) if id == name);
    if !is_ident(i, "unsafe") {
        return None;
    }
    let mut next = i + 1;
    if opens_block(tts.get(next)) {
        return Some(next);
    }
    if is_ident(next, "extern") {
        next += 1;
        if matches!(tts.get(next), Some(TokenTree::Literal(_))) {
            next += 1;
        }
    }
    // The parameters directly after `fn` make it a pointer type.
    let is_item = is_ident(next, "fn")
        && !matches!(tts.get(next + 1), Some(TokenTree::Group(g)) if g.delimiter() == Delimiter::Parenthesis);
    if !is_item {
        return None;
    }
    let end = (next..tts.len()).find(|&j| {
        opens_block(tts.get(j)) || matches!(&tts[j], TokenTree::Punct(p) if p.as_char() == ';')
    })?;
    opens_block(tts.get(end)).then_some(end)
}

/// Whether `tt` is the `#` that starts the attribute a doc comment lexes to.
/// Its tokens all have the span of the comment.
fn is_doc_comment(tt: &TokenTree) -> bool {
    matches!(tt, TokenTree::Punct(p) if p.as_char() == '#'
        && p.span().source_text().is_some_and(|text| text.starts_with('/')))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::quality::source::analyze;
    use std::collections::HashMap;

    /// Counts `text`, and checks that the counted lines are the ones that end
    /// in `//+`.
    fn check(text: &str) {
        let mut lines = BTreeSet::new();
        mark(text.parse().unwrap(), false, &mut lines);
        let marked: BTreeSet<usize> = text
            .lines()
            .enumerate()
            .filter(|(_, line)| line.ends_with("//+"))
            .map(|(i, _)| i + 1)
            .collect();
        assert_eq!(lines, marked, "{text}");
        assert_eq!(count(text, text.parse().unwrap()), marked.len());
    }

    #[test]
    fn blocks_count_from_brace_to_brace_and_nested_ones_once() {
        check(
            r#"
fn f(p: *const u8) -> u8 {
    let a = unsafe { *p }; //+
    let b = unsafe { //+
        let c = unsafe { *p }; //+
        unsafe { //+
            c + *p //+
        } //+
    }; //+
    a + b
}
"#,
        );
    }

    #[test]
    fn comments_and_blank_lines_in_a_block_do_not_count() {
        check(
            r#"
fn f() {
    unsafe { //+
        // a comment

        /* unsafe {
           } */
        /// a doc comment
        fn nested_safe() {} //+
        /** a doc
            comment */
        mod m { //+
            //! an inner doc comment
        } //+
        #[doc = "written out"] //+
        g(); //+
    } //+
}
"#,
        );
    }

    #[test]
    fn bodies_of_unsafe_functions_count_without_their_signature() {
        check(
            r#"
unsafe fn a() { g() } //+
pub const unsafe fn b(
    p: *const u8,
) -> u8
where
    u8: Copy,
{ //+
    unsafe { *p } //+
} //+
pub unsafe extern "C" fn c() { //+
} //+
impl S {
    unsafe fn d(&self) { //+
    } //+
    fn safe(&self) {
    }
}
unsafe trait T {
    unsafe fn declared(&self);
    fn safe(&self) {
    }
    unsafe fn provided(&self) { //+
    } //+
}
"#,
        );
    }

    #[test]
    fn other_uses_of_the_keyword_count_nothing() {
        check(
            r##"
unsafe impl Send for S {
}
unsafe extern "C" {
    fn c();
    pub unsafe fn d();
}
#[unsafe(no_mangle)]
pub extern "C" fn e() {
}
type F = unsafe extern "C" fn(u8) -> u8;
fn takes(f: unsafe fn(u8)) {
}
// unsafe { in a comment }
/// unsafe { in a doc comment }
const S: &str = "unsafe { in a
string }";
const R: &str = r#"unsafe fn f() {
raw }"#;
"##,
        );
    }

    #[test]
    fn macros_count_where_the_block_is_written() {
        check(
            r#"
macro_rules! read {
    ($p:expr) => {
        unsafe { //+
            *$p //+
        } //+
    };
}
macro_rules! define {
    ($name:ident) => {
        unsafe fn $name() { //+
        } //+
    };
}
fn f(p: *const u8) {
    read!(p);
    println!(
        "{}",
        unsafe { *p }, //+
    );
}
"#,
        );
    }

    #[test]
    fn a_string_counts_its_lines_except_the_blank_ones() {
        let text = "fn f() {\n    unsafe {\n        g(\"a\n\n  // b\")\n    }\n}\n";
        assert_eq!(count(text, text.parse().unwrap()), 4);
    }

    #[test]
    fn a_file_contributes_no_more_than_its_code_lines() {
        let file = |name: &str| {
            analyze(
                name.into(),
                "fn f() {\n    unsafe {\n        g()\n    }\n}\n",
            )
        };
        let files = [file("src/a.rs"), file("src/copy_of_a.rs"), file("src/b.rs")];
        let counted = |by_file: &[(&str, usize)]| RustCodeLines {
            count: by_file.iter().map(|(_, n)| n).sum(),
            counter: "cloc".into(),
            by_file: by_file
                .iter()
                .map(|(file, n)| (file.to_string(), *n))
                .collect::<HashMap<_, _>>(),
        };
        // cloc leaves out the copy, and reads less in src/b.rs.
        let lines = counted(&[("src/a.rs", 5), ("src/b.rs", 2)]);
        assert_eq!(total(&files, &lines).unwrap(), 3 + 2);

        let broken = [analyze("src/a.rs".into(), "fn f() { \"unterminated }")];
        assert!(matches!(
            total(&broken, &lines),
            Err(MeasureError::NotRun(_))
        ));
    }
}
