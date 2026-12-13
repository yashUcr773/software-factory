# Stack detection and default commands

Defaults to propose, not to apply blindly. Prefer commands already defined in the repo (package.json scripts, Makefile targets, CI workflow steps). Coverage must produce a report the gate can parse: `lcov`, `cobertura` (XML), `coverage-json` (coverage.py JSON) or `go` (Go coverprofile).

## JavaScript / TypeScript (package.json)

- Package manager from the lockfile: `pnpm-lock.yaml` → pnpm, `yarn.lock` → yarn, `bun.lock`/`bun.lockb` → bun, `package-lock.json` → npm.
- Test runner from devDependencies.

| Runner | test | test_files | coverage (→ `coverage/lcov.info`, format `lcov`) |
|---|---|---|---|
| Vitest | `npx vitest run` | `npx vitest run {files}` | `npx vitest run --coverage --coverage.reporter=lcov --coverage.reporter=text-summary` (needs `@vitest/coverage-v8`) |
| Jest | `npx jest` | `npx jest {files}` | `npx jest --coverage --coverageReporters=lcov --coverageReporters=text-summary` |
| Mocha | `npx mocha` | `npx mocha {files}` | `npx c8 --reporter=lcov --reporter=text-summary mocha` (needs `c8`) |

- lint: the `lint` script if present, else `npx eslint .` when an ESLint config exists.
- typecheck: the `typecheck` script if present, else `npx tsc --noEmit` when `tsconfig.json` exists.
- tests.patterns: `**/*.test.*`, `**/*.spec.*`, `**/__tests__/**`.

## Python (pyproject.toml, setup.cfg, requirements*.txt)

- Runner prefix: `uv run` (uv.lock), `poetry run` (poetry.lock), `pdm run` (pdm.lock), else plain.
- test: `pytest -q`; test_files: `pytest -q {files}`.
- coverage: `pytest -q --cov --cov-report=lcov:coverage/lcov.info` (pytest-cov ≥ 4.1), format `lcov`. Alternative: `coverage run -m pytest -q && coverage json -o coverage/coverage.json`, format `coverage-json`.
- lint: `ruff check .` (or flake8 if configured). typecheck: `mypy .` or `pyright` if configured.
- tests.patterns: `**/test_*.py`, `**/*_test.py`, `**/tests/**`.

## Go (go.mod)

- test: `go test ./...`; test_files: null (Go tests run per package).
- coverage: `go test ./... -coverprofile=coverage.out`, format `go`, report `coverage.out`.
- lint: `golangci-lint run` if installed, else `go vet ./...`. typecheck: `go build ./...`.
- tests.patterns: `**/*_test.go`.

## Rust (Cargo.toml)

- test: `cargo test`; test_files: null.
- coverage: `cargo llvm-cov --lcov --output-path coverage/lcov.info` (needs cargo-llvm-cov), format `lcov`.
- lint: `cargo clippy -- -D warnings`. typecheck: `cargo check`.
- tests.patterns: `**/tests/**` (unit tests inside `src/` are in-file; the lock covers files under `tests/`).

## Ruby (Gemfile)

- test: `bundle exec rspec`; test_files: `bundle exec rspec {files}`.
- coverage: SimpleCov with `simplecov-lcov` writing `coverage/lcov.info`, format `lcov`.
- lint: `bundle exec rubocop`.
- tests.patterns: `**/spec/**`, `**/test/**`.

## JVM (Gradle / Maven) and .NET

- test: `./gradlew test`, `mvn -q test`, or `dotnet test`.
- Coverage: JaCoCo XML is **not** parsed directly. Options: produce Cobertura XML (for example with a JaCoCo-to-Cobertura converter in the coverage command), or set `coverage.enforce` to false and say so in the review.
- .NET: `dotnet test --collect:"XPlat Code Coverage"` writes Cobertura XML under a GUID folder; add a step that copies it to a fixed path such as `coverage/coverage.cobertura.xml`, format `cobertura`.
- tests.patterns: `**/*Test.java`, `**/*Tests.cs`, `**/src/test/**`.

## Monorepos

Prefer the root command that runs every package (`pnpm -r test`, `turbo run test`, `nx run-many -t test`). If coverage reports are per package, the coverage command must merge them into one report (for example with `lcov-result-merger`). Ask the user if this is unclear.
