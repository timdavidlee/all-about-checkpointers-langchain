# CLAUDE.md

## What this repo is

Reference collection. Docs + runnable snippets explaining how LangChain /
LangGraph checkpointing works. Not a library. Nothing here ships, nothing here
gets imported by other projects.

Audience: senior engineers. Assume they know Python, async, and graph
execution. Skip tutorials. Explain mechanism, not syntax.

## Voice

Telegraphic. Drop articles and copulas where meaning survives. Short lines.
Nouns and verbs, few qualifiers.

- Yes: "Checkpointer writes one tuple per superstep. Thread ID scopes the series."
- No: "The checkpointer is responsible for writing a tuple for each superstep,
  and the thread ID is what scopes that series of writes."

Applies to README, notes, docstrings, commit messages. Prose in the repo, and
prose written about the repo, both follow it.

## What belongs here

- Runnable snippets. Self-contained, single concept each, minimal deps.
- Notes explaining a mechanism: what the checkpointer stores, when, keyed by what.
- Comparison writeups across savers (memory / sqlite / postgres / custom).
- Gotchas with a reproduction.

## What does not

- Package scaffolding, `setup.py`, publishing config, versioning.
- Shared abstractions or a "framework" wrapping the snippets. Duplication across
  snippets is correct — each one reads standalone.
- Test suites, CI, coverage gates. A snippet proves itself by running.
- Vendored library source. Link to upstream or quote the minimum.

## Tooling

uv owns the environment. `uv sync` at the repo root; `uv run python <path>` to
run anything. Never `pip install` into an ad-hoc venv — deps belong in the root
`pyproject.toml` so every snippet resolves the same versions.

Python 3.14, pinned in `.python-version`. CPython has no LTS track; the pin
tracks latest stable. `uv.lock` is committed — reproducing an old snippet's
behavior needs the versions it ran under.

Ruff lints and formats: `uv run ruff check .`. Config lives in `pyproject.toml`.
Rules are chosen to catch defects and keep files uniform, not to push toward
abstraction. When a lint fights a snippet's teaching value, add a scoped
per-file-ignore with a comment saying why — do not restructure the snippet to
please the linter.

`pyproject.toml` is a dependency manifest, not packaging. `[tool.uv] package =
false` is load-bearing. Adding a build backend, a version bump, or publishing
config contradicts the section above.

## Snippet conventions

- One file, one concept. Filename names the concept, not a number.
- Header comment: what it demonstrates, what to look at in the output.
- `if __name__ == "__main__":` entry point. Runs with no arguments, no env setup
  beyond documented deps.
- Print state transitions. Reader learns from output, not from reading code.
- Deps declared at top of file in a comment. No shared requirements file until
  one is actually needed.

## Sample output

Dumped payloads — serialized checkpoint tuples, state snapshots — go in a
`samples/` directory next to the code that produced them. Not one shared folder
at the root; the standalone rule holds.

Root `.gitattributes` marks `**/samples/**` as `-diff -merge
linguist-generated=true`. Reference material, not source. Read it, do not review
it line by line.

No LFS. Files are kilobytes, and a pointer file would defeat reading them on
GitHub. If a dump ever gets large enough to matter, trim what it captures first.

Dump deterministically where determinism is free — sorted keys, stable indent,
scrub absolute paths. Re-dumping the same store then costs no new blob.

Do not normalize away what the sample exists to show. Checkpoint ids,
timestamps, and channel versions change every run; that is the mechanism, not
noise. Regenerate when behavior changes, not as a habit.

## Working here

- Verify against installed library version before writing. Checkpointer APIs
  moved across versions — `BaseCheckpointSaver` signatures, `MemorySaver` vs
  `InMemorySaver` naming, sync/async split. Grep the installed package, don't
  recall.
- Run the snippet. Paste real output into notes. No hypothetical transcripts.
- README carries the index. New snippet, new index line, same commit.
