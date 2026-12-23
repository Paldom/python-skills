# import-linter contracts

Checked with import-linter 2.18 (2026-12-17). Configuration lives in
`[tool.importlinter]` in `pyproject.toml` (or `.importlinter` / `setup.cfg`); keep one.

**Contents:** [Setup](#setup) · [Contract types](#contract-types) ·
[Existing violations](#existing-violations) · [Type-checking imports](#type-checking-imports) ·
[Running](#running) · [Limits](#limits)

## Setup

```toml
[tool.importlinter]
root_package = "yourpackage"          # several: root_packages = ["a", "b"]
```

`root_package` is the **import** name. import-linter imports nothing from your code
at run time but must be able to locate the package: install the project into the
environment, or run with `PYTHONPATH=src`. A module named in a contract that does not
exist stops the run with `Module '…' does not exist.` — a useful typo check.

## Contract types

One contract per boundary the user stated. Give each a `name` that reads as the rule.

**forbidden** — these modules must not import those (descendants included):

```toml
[[tool.importlinter.contracts]]
name = "domain does not import infra"
type = "forbidden"
source_modules = ["yourpackage.domain"]
forbidden_modules = ["yourpackage.infra"]
```

Also the way to keep a third-party package out of a layer
(`forbidden_modules = ["sqlalchemy"]`, with `include_external_packages = true` under
`[tool.importlinter]`).

**layers** — an ordered stack; a layer may import only from layers *below* it:

```toml
[[tool.importlinter.contracts]]
name = "layered architecture"
type = "layers"
layers = ["yourpackage.api", "yourpackage.domain", "yourpackage.infra"]
```

The list is top to bottom: here `api` may import `domain` and `infra`, `infra` may
import neither. Getting the order backwards produces a contract that fails on every
legitimate import — check it against one real import before trusting it.

**independence** — these modules must not import each other in either direction:

```toml
[[tool.importlinter.contracts]]
name = "features are independent"
type = "independence"
modules = ["yourpackage.billing", "yourpackage.search"]
```

**acyclic_siblings** — no import cycles between the sibling subpackages of each
ancestor, checked recursively. This is the contract for "block circular imports";
unlike `independence` it still allows a one-way dependency:

```toml
[[tool.importlinter.contracts]]
name = "no cycles between sibling modules"
type = "acyclic_siblings"
ancestors = ["yourpackage"]
```

## Existing violations

Do not delete or loosen a contract because legacy code breaks it. List the known
imports and burn the list down:

```toml
[[tool.importlinter.contracts]]
name = "domain does not import infra"
type = "forbidden"
source_modules = ["yourpackage.domain"]
forbidden_modules = ["yourpackage.infra"]
ignore_imports = [
    "yourpackage.domain.price -> yourpackage.infra.db",   # legacy, tracked in #123
]
```

Each entry is `importer -> imported`, with a reason. New violations still fail.

## Type-checking imports

```toml
[tool.importlinter]
root_package = "yourpackage"
exclude_type_checking_imports = true
```

With this on, imports inside `if TYPE_CHECKING:` are left out of the graph. Decide it
deliberately: a type-only import across a boundary is still a coupling, so leave the
option off unless the team has agreed type references may cross layers.

## Running

```bash
uv run lint-imports                       # all contracts; exit 1 if any is broken
uv run lint-imports --contract <id>       # one contract (needs an `id` on the contract)
uv run lint-imports --verbose             # show graph building and each check
```

Output names the broken contract and the import chain with line numbers
(`pkg.domain.price -> pkg.infra.db (l.2)`), which is what to quote back to the user.

## Limits

- Static imports only: `importlib.import_module("…")` and plugin entry points are
  invisible.
- It constrains imports, not calls. "Never call `os.system`" is Ruff `TID251`
  (python-lint).
- Namespace packages and multi-package monorepos need every root listed in
  `root_packages`; verify with one planted violation per root.
