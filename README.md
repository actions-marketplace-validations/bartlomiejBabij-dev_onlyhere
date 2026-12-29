<h1 align="center">onlyhere</h1>

<p align="center">
  <b><code>git bisect</code> for "works on my machine"</b><br>
  Finds the file, variable or setting that makes your project work only on your computer.
</p>

<p align="center">
  <a href="https://github.com/bartlomiejBabij-dev/onlyhere/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/bartlomiejBabij-dev/onlyhere/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/bartlomiejBabij-dev/onlyhere/releases"><img alt="Latest release" src="https://img.shields.io/github/v/release/bartlomiejBabij-dev/onlyhere"></a>
  <img alt="Dependencies: none" src="https://img.shields.io/badge/dependencies-none-brightgreen">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue"></a>
</p>

<p align="center">
  <img src="docs/demo.svg" width="850" alt="onlyhere runs a test here and in a fresh clone. It fails in the clone, so onlyhere follows the error messages and finds two reasons: weather/lib/ is ignored by a .gitignore rule that was meant for something else, and WEATHER_API_KEY is only set in .env.">
</p>

Your tests pass. CI is red, or a new colleague cannot start the app. Something on your computer makes
the difference, and git knows nothing about it: an ignored file, a line in `.env`, an export in your
shell profile, the folder next to the repository.

`onlyhere` finds it. It runs your command in your folder and in a fresh clone. If only yours passes, it
searches everything the two do not share, the way `git bisect` searches commits, until the smallest set
that matters is left. Then it tells you how to fix it for everyone.

## Quick start

```sh
curl -fsSL https://raw.githubusercontent.com/bartlomiejBabij-dev/onlyhere/main/install.sh | sh
cd your-project
onlyhere -- npm test        # or pytest, go test ./..., cargo build, make
```

This puts one file into `~/.local/bin`. It needs git and Python 3.9 or newer, and nothing else: no
packages, no account, no Docker. To see it work before you try it on your own code, run `onlyhere demo`.

<details>
<summary>Other ways to install</summary>

| With | Command |
| --- | --- |
| [uv](https://docs.astral.sh/uv/), without installing | `uvx --from git+https://github.com/bartlomiejBabij-dev/onlyhere onlyhere` |
| [pipx](https://pipx.pypa.io) | `pipx install git+https://github.com/bartlomiejBabij-dev/onlyhere` |
| A download, also on Windows | Get `onlyhere.pyz` from the [latest release](https://github.com/bartlomiejBabij-dev/onlyhere/releases/latest) and run `python onlyhere.pyz` |
| The source code | `make install` |

</details>

## Why onlyhere?

- **Proof, not guesses.** It runs your command with and without each suspect. What is left at the end is
  the smallest set that makes the clone pass.
- **A handful of runs.** It reads the error message first, like you would, and adds what the message
  mentions. It only bisects when the messages stop helping.
- **Any language, no setup.** It only looks at whether your command succeeds.
- **Your folder is safe.** After the first normal run, everything happens in a temporary clone, which is
  deleted at the end, also when you press Ctrl-C.
- **Nothing to trust blindly.** One file of about 80 kB, no network requests, no telemetry. It
  names your variables and never prints their values.

## Find out why it only works here

A Next.js app lives in one repository with a Python backend, and `.gitignore` started as
[GitHub's template for Python](https://github.com/github/gitignore/blob/main/Python.gitignore). That
template ignores `lib/`. The rule is meant for build output, but it hides `src/lib/` too. Git status is
clean, the build passes, and it fails for everybody else:

```console
$ onlyhere -- npx next build
  ✓ here                                                       passes       1.21s
    installed packages come along: node_modules
    as copies, because links do not work here: 391 MB
  ✗ fresh clone                                                exit 1       3.21s
      Error: Module not found: Can't resolve '@/lib/utils'
  ✓ + src/lib/                                                 passes       3.81s

It only works here because of 1 thing a fresh clone does not have:

  1. src/lib/
     ignored by .gitignore:2 (lib/), which probably means something else
     fix  change lib/ to /lib/ in .gitignore:2, so it only matches at the top, then git add
          src/lib/

Proof: the clone fails without it and passes with it (4 runs, 10.1s).
```

Sometimes a command fails without saying why. Then `onlyhere` adds everything your machine has and
bisects. In this run, 387 things were different and two of them mattered, an ignored folder and `TZ`:

```console
$ onlyhere -- python3 check.py
  ✓ here                                                       passes       0.02s
  ✗ fresh clone                                                exit 1       0.02s
  ✓ + everything else on this machine                          passes       0.02s
  ✓ narrowed 387 differences down to 2                         20 runs      0.97s
```

It compares

- files that are ignored or were never added, and your uncommitted changes
- every key in your `.env` files and every variable from your shell
- personal settings such as `~/.gitconfig`, `~/.npmrc` and `~/.aws`
- folders outside the repository that a dependency or a symlink points to
- submodules, lost executable bits, and edits that git was told not to show

## Check a project in a second

Without a command, `onlyhere` runs none of your code. It reads the repository and lists what will break
elsewhere. Of 38 popular repositories, most took less than a second and the largest less than four.

```console
$ onlyhere
  ✗ src/lib/ is not in git, but src/components/button.tsx imports it                  not-in-git
    src/components/button.tsx:1
    elsewhere  Module not found: Can't resolve '@/lib/utils'
    fix        change lib/ to /lib/ in .gitignore:2, so it only matches at the top, then git add
               src/lib/

  ✗ ./Button is src/components/button.tsx in git                                     import-case
    src/components/Checkout.tsx:1
    elsewhere  Module not found: Can't resolve './Button', because Linux tells upper and lower
               case apart
    fix        write it exactly like the file name: button.tsx

  ✗ STRIPE_SECRET_KEY from .env is documented nowhere                           env-undocumented
    src/components/Checkout.tsx:2
    elsewhere  STRIPE_SECRET_KEY is undefined, usually with an error far away from the cause
    fix        add STRIPE_SECRET_KEY= to .env.example, without the values

  ✗ Node.js: your machine, .nvmrc, CI and Docker disagree                          version-drift
    your machine  22.24.0
    .nvmrc        20         .nvmrc:1
    CI            24         .github/workflows/ci.yml:10
    Docker        18-alpine  Dockerfile:1
    fix        pick one version, and let CI read it: node-version-file: .nvmrc

  ✗ scripts/release.sh is run as a program, but git stores it as not executable         exec-bit
    package.json:3
    elsewhere  ./scripts/release.sh: Permission denied
    fix        git update-index --chmod=+x scripts/release.sh

It works here. 5 problems say it may not work anywhere else.
More about a check: onlyhere explain not-in-git
```

| Check | Finds |
| --- | --- |
| `not-in-git` | Code imports a file that git ignores or never got |
| `import-case` | `./Button` for a file called `button.tsx`: fine on macOS and Windows, broken on Linux |
| `env-undocumented` | Variables that only your `.env` or your shell sets |
| `version-drift` | Different Node.js, Python, Go, Ruby, Java, PHP, Rust… versions on your machine, in `.nvmrc`, CI and Docker |
| `lockfile` | A lockfile that git ignores, that is out of date, or that has a rival from another package manager |
| `home-path` | `/Users/anna/data/train.csv` in the code |
| `outside-repo` | `file:../design-system`, `replace ../shared`, symlinks to other places |
| `exec-bit` | `./build.sh: Permission denied`, because git lost the executable bit |
| `crlf-script` | `bad interpreter: /bin/bash^M`, because of Windows line endings |
| `mac-only-shell` | `sed -i ''`, `date -v`, `stat -f`: they only work on macOS |
| `hidden-edits` | Local changes behind `skip-worktree` or `assume-unchanged` |
| `path-collision` | Two paths that are the same on macOS and Windows |
| `docker-context` | `COPY . .` that takes your `node_modules` into the image |

`onlyhere explain import-case` says why it works on your machine, what others see, and how to fix it.

If a finding is fine the way it is, write `onlyhere-ignore` in a comment on that line. For more than one
line, there is `.onlyhereignore`:

```
# a whole check, a check in some files, a few variables, or everything in a directory
mac-only-shell
home-path: tools/*.py
env-undocumented: LEGACY_*
examples/
```

## Before each commit and in CI

A [pre-commit](https://pre-commit.com) hook helps the most, because it runs before the broken commit
exists:

```yaml
repos:
  - repo: https://github.com/bartlomiejBabij-dev/onlyhere
    rev: v0.1.1
    hooks:
      - id: onlyhere
```

On GitHub, the findings appear next to the lines of a pull request:

```yaml
steps:
  - uses: actions/checkout@v7
  - uses: bartlomiejBabij-dev/onlyhere@v0.1.1
```

Does your project pass? Tell people:
[![works: not only here](https://img.shields.io/badge/works-not_only_here-brightgreen)](https://github.com/bartlomiejBabij-dev/onlyhere)

```md
[![works: not only here](https://img.shields.io/badge/works-not_only_here-brightgreen)](https://github.com/bartlomiejBabij-dev/onlyhere)
```

## With coding agents

An agent that reports "all tests pass" is right, on your machine, with your `.env` and your ignored files.
Let it check the rest too. Put this into `AGENTS.md`, or whatever file your agent reads:

```md
Before you call a task done, run: onlyhere --format json -- <test command>
If "outcome" is "only-here", fix everything in "causes" and run it again.
```

The exit code is 0 if it works elsewhere too, 1 if it only works here, and 2 if it could not tell. The
JSON has a name, a reason and a fix for every cause.

## How it works

1. It runs your command in your folder. If that fails, there is nothing to compare, and it says so.
2. It clones the current commit into a temporary directory. The clone gets a clean environment: your
   `PATH` and toolchains, but not your project variables or personal settings. Installed packages such
   as `node_modules` and `.venv` come along, because everybody can install those.
3. If the clone fails, it looks in the output for anything that only exists on your machine, adds it, and
   tries again. Often this is all it takes.
4. If nothing in the output helps, it adds everything and bisects for the smallest part that is enough.
5. It takes away each remaining cause once more, to make sure that all of them are needed.

## Limits

- Both runs happen on the same computer, so they share the operating system, compilers and local
  databases. The scan covers different versions, but not a missing system library.
- Your command runs several times. Give it tests or a build, not a deployment.
- Packages in the clone are links to yours. If your command changes files inside `node_modules`, use
  `--deps copy`. To test the installation as well, run `onlyhere "npm ci && npm test"`.
- Tests that fail at random confuse it, like any other bisection.
- Windows support is experimental.

## Other tools

- **Linters and type checkers** look at your disk, where the ignored file exists.
- **A fresh clone by hand** tells you that something is missing. `onlyhere` tells you what.
- **[act](https://github.com/nektos/act)** runs GitHub workflows in Docker. It is good for debugging the
  workflow itself, less so for finding out what your computer has and the container does not.
- **Dev containers and Nix** prevent the problem, if the whole team uses them. `onlyhere` works on the
  project as it is today.

## Contributing

Do you know another way for something to work on one machine only? That is the most useful
[issue](https://github.com/bartlomiejBabij-dev/onlyhere/issues) you can open. The code has no
dependencies, so `python3 -m unittest` runs all tests right after cloning.
[CONTRIBUTING.md](CONTRIBUTING.md) explains how to add a check.

If `onlyhere` saved you an afternoon, a star helps others find it.

## License

[MIT](LICENSE)
