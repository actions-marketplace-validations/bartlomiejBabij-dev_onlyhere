# Contributing

Thank you for helping. There is nothing to install: clone the repository and run

```sh
python3 -m unittest          # all tests, about 12 seconds
make demo                    # the program itself, from the source code
```

`make lint` checks the style with [ruff](https://docs.astral.sh/ruff/). `make help` lists the rest.

## Report something

- **It blamed the wrong thing, or a finding is wrong.** Please open an issue with the output. False alarms
  are the worst bug this project can have, because people stop reading after the second one.
- **It missed something.** Tell us what only worked on your machine, and what the error was elsewhere.
  `onlyhere -v -- <command>` shows everything the command printed.

## Where things are

| File | What it does |
| --- | --- |
| `investigate.py` | The search: runs the command, follows error messages, bisects |
| `differences.py` | What this machine has and a clone does not, and the advice for each |
| `sandbox.py` | The temporary clone and its clean environment |
| `command.py` | Runs the command and picks the line that says what went wrong |
| `scan.py`, `checks/` | The scan. Every check is one `Check` object |
| `declared.py` | Reads versions from `.nvmrc`, `package.json`, workflows, Dockerfiles and more |
| `yamlite.py`, `tomlite.py` | Small readers, because Python has no YAML and only got TOML in 3.11 |

## Add a check

1. Write a function in `src/onlyhere/checks/` that takes a `Repo` and yields `Finding` objects.
2. Describe it with a `Check`: the errors people see elsewhere, why it works here, and the fix.
   `onlyhere explain` prints this text.
3. Add it to `CHECKS` in `scan.py` and to the table in the README.
4. Write two kinds of tests in `tests/test_checks.py`: what it has to find, and what it has to leave alone.
5. Scan a few large repositories that you know. If a finding there is not worth fixing, the check is too
   eager.

## Rules

- Only the Python standard library, and Python 3.9 has to be able to run it.
- The original repository is only read. Everything else happens in the clone.
- Never print the value of a variable. The name is enough.
- Say what to do, not only what is wrong.

## Release a version

1. Change the version in `src/onlyhere/__init__.py`, and the `rev:` and `@v…` examples in the README.
2. Describe the changes in `CHANGELOG.md`, and merge everything.
3. Run `gh release create v0.2.0 --generate-notes`. The release workflow attaches `onlyhere.pyz`.
