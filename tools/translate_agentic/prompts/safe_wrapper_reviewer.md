## References and `transmute` in the wrapper layer

Also do this check, as check 7. In `src/wrap/`, without `src/wrap/rt/`, report as a finding each
use of `transmute`, and each function that returns a reference whose lifetime is not tied to a
parameter (`'static`, or a lifetime that no parameter has). Do not judge whether it is sound.
