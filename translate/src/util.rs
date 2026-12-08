//! Utility functions that don't really belong in any other module.

/// Sets the umask value for this process to a value that makes files and directories only
/// accessible by this user. This applies to all new files and directories created by the process,
/// and is inherited by subprocesses as well.
///
/// This is used by the `translate` binary to make its output and diagnostics directories
/// not-world-accessible.
pub fn set_user_only_umask() {
    // Safety: This is only unsafe because libc marks all its bindings as unsafe by default. The
    // `umask` function cannot induce UB.
    unsafe {
        libc::umask(0o077);
    }
}

/// Sets `TMPDIR` for this process and its subprocesses to
/// [`large_temp_dir`](harvest_core::utils::large_temp_dir): an existing `TMPDIR` stays, otherwise
/// it becomes `/var/tmp`. Without it, test suites, compilers and other tools that the process
/// starts put their temporary files in `/tmp`, which is often a small tmpfs in memory. An agent
/// still gets its own `TMPDIR` from the framework.
///
/// # Safety
///
/// Changes the environment (see [`std::env::set_var`]): call it while the process has only one
/// thread.
pub unsafe fn set_large_temp_dir() {
    // Safety: the caller guarantees that no other thread reads or writes the environment.
    unsafe { std::env::set_var("TMPDIR", harvest_core::utils::large_temp_dir()) };
}
