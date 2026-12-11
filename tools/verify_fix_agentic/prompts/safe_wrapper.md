# A translation with safe API wrappers

The crate follows a design: the files `scout/safe_wrapper/DESIGN_<unit>.md`.

- The task message of a translator also contains this line, for the design sections of its C
  files: `Read the sections <names> of <design file>.`
- `PLAN.md` and the design files record where the crate deviates from the sizes and the layouts
  of the C code. Other code relies on these deviations.
