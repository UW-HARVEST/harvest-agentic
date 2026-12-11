# Trusted code that translators added: a check of the reviewer

Do this check after the checks of your role file, as check 7.

In `src/wrap/`, without `src/wrap/rt/`, list:

- each function that `scout/safe_wrapper/skeleton/wrap/` does not have, that is not an `unsafe fn`,
  and whose body has `unsafe`,
- each use of `transmute`,
- each function that returns a reference whose lifetime is not tied to a parameter (`'static`, or
  a lifetime that no parameter has).

Report each one as a finding, with the file and the function. Do not judge whether it is sound.
