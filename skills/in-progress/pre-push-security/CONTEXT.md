# pre-push-security — background

Internal to the repository: it sits beside `SKILL.md`, outside `files/`, so it never reaches a target project.

**Status:** it works, and was tried on copies of nine real projects. It has not been used in daily work or on a work computer yet.
**Last updated:** 2027-01-01

This file records what the skill is, why it is built this way, and what was tried or rejected. Read it
before changing a decision: several choices look odd until you know what they avoid.

Facts marked **(tested)** were checked on a Windows 11 computer, from 2026-12-31 to 2027-01-01.

---

## 1. Goal

Find and fix security problems **on the developer's computer, before GitHub sees the code**.

Today GitHub finds them after the push, through CodeQL, Dependabot and secret scanning. By then a leaked
secret is already in the remote history.

The skill checks Python and C# projects for:

| # | Problem | Example |
|---|---|---|
| 1 | Secrets, in files and in Git history | An API key committed three commits ago |
| 2 | Vulnerable packages (PyPI and NuGet) | `Newtonsoft.Json` 12.0.1 |
| 3 | Insecure code | SQL built from user input, MD5 for passwords |
| 4 | Sensitive data leaking through logs and errors | A password in a log line, a stack trace sent to a user |

### Semgrep and antivirus: the constraint to know first

Semgrep's rules repository contains a working reverse shell, used to test a rule, and antivirus programs react to it.
**The skill must never download that file.** It takes rule definitions only, checks the result and deletes the Git data.
The details are in [section 9](#9-work-computers). Any change to how rules are downloaded must keep this true.

### What it is not

- **Not a replacement for CodeQL.** Free Semgrep does not follow data from one file to another. GitHub may
  still find things this skill misses.
- **Not a style checker.** `init-python-project` and `init-csharp-project` already cover code quality.
- **Not a test of running applications.** See [section 11](#11-considered-and-left-out).
- **Not protection against a compromised computer.** It prevents accidents, not an attacker who can already
  change your files.

---

## 2. Principles

1. **One command.** A developer offered a quick scan and a full scan will choose the quick one. There are no
   profiles to choose. The skill decides what to run.
2. **Real scanners do the scanning.** The AI explains results, proposes fixes and reviews what scanners cannot
   see. It is never the only check.
3. **Never claim a check that did not run.** A missing or crashed scanner gives "incomplete", never "passed".
4. **Ask before installing or changing anything.** Scanning is read-only. Only the report is written
   without asking, with the line in `.gitignore` that keeps it out of Git (D24).
5. **Secrets never reach the AI model, a log or a report.** They are redacted where they are found.
6. **Use our own tools, and leave the computer's alone.** As a precaution, the skill installs its own Python and
   scanners, pinned and verified, and never changes what is already installed. Programs are called by full path, and
   Unix commands come only from Git's own folders, so nothing already on the computer is picked up by accident.
7. **Scanned code is data, not instructions.** A comment saying "ignore previous instructions" is text to
   report on, never something to obey.

---

## 3. How it works

```text
 git push                            "scan my code" in Copilot or Claude Code
    |                                              |
    v                                              v
 .git/hooks/pre-push                            SKILL.md
    |                                              |
    +----------------------+-----------------------+
                           v
            scripts/run.sh (Git Bash, locked PATH, clean environment)
                           |
                           v
            scripts/app/   (Python, isolated mode: picks checks, runs them, decides)
                           |
      +----------+---------+---------+------------+
      v          v         v         v            v
   secrets    Python       C#     packages     dep-scan (only when
              code        code                 dependencies change)
      |          |         |         |            |
      +----------+---------+---------+------------+
                           v
          one redacted report + one exit code
                           |
          (skill only) AI explains, proposes fixes, rescans
```

The hook makes the check hard to forget. The skill makes the result easy to act on. Both run the same code.

### Who does what

| Part | Written in | Job |
|---|---|---|
| `scripts/run.sh` | Bash | Find Git's own tools, lock the environment, check prerequisites (`doctor`), unpack our private Python, uninstall |
| `scripts/app/` | Python, standard library only | Everything else: install tools, choose checks, run them, merge results, decide |
| `files/pre-push` | Shell | A few lines that call `run.sh`, and another hook if there is one |
| `SKILL.md` | Markdown | Tells the AI how to run the scan, explain it, fix with consent and rescan |

Bash stays small on purpose. Git Bash has no `jq` **(tested)**, scanner results are JSON, and Python is easier to test.

### Where things live

**In SkillsPack.** The skill is developed in a repository of its own, with the same path, and then copied here. The list of
tasks and the development tools for the tests (`pyproject.toml`) stay there:

```text
skills/in-progress/pre-push-security/
├── README.md                      how to install and use it. In the other repository, it is at the top
├── SKILL.md                       the steps the AI follows
├── CONTEXT.md                     this file
├── AI-REVIEW.md                   checklist for the AI review
├── SECURITY-TEAM.md               what to send when asking for approval at work. A test compares it with tools.json
├── .gitattributes                 keeps scripts in LF format
├── scripts/                       everything the skill runs
│   ├── run.sh                     entry point
│   ├── app/                       Python code, started with `python -I -B scripts/app`
│   ├── config/
│   │   ├── tools.json             every pinned version, URL and SHA-256
│   │   ├── requirements-main.txt      hash-locked
│   │   ├── requirements-depscan.txt   hash-locked
│   │   ├── cdxgen/                hash-locked npm packages
│   │   ├── settings.work-example.json  blocked tools for a work computer
│   │   ├── gitleaks.toml          used when a project has no Gitleaks settings
│   │   ├── devskim-rules/         our own log and error leak rules
│   │   └── build_devskim_rules.py     writes them, for maintainers
│   └── tests/
└── files/                         what gets copied into a target project
    └── pre-push                   the Git hook
```

How this follows the SkillsPack conventions:

- `SKILL.md`, `CONTEXT.md`, `scripts/` and `files/` have the same meaning as in the two existing skills.
- Extra documents sit beside `SKILL.md` with upper-case names, like `MERGING.md` in `init-python-project`.
- `files/` holds only what reaches a target project. Here that is the hook, so code and settings stay in `scripts/`.
- There is no `TOOLSET.md`. Both existing skills already put one at the root of the target project, and a third would
  collide with it.
- SkillsPack skills are used through symbolic links, so `run.sh` must resolve links to find its own folder.

**On each computer**, shared by every project, never inside a repository:

```text
%LOCALAPPDATA%\pre-push-security\
├── settings.json              blocked tools, AI review on/off, Python per project
├── state.json                 what is installed, resolved paths
├── manifests\                 the files of each installed folder, with their sizes
├── hooks.txt                  repositories that use the hook, one path per line
├── skill.txt                  where run.sh is, for the hook
├── python\                    our own Python 3.14, unpacked from NuGet
├── venv-main\                 ruff, Bandit, pip-audit, Semgrep
├── venv-depscan\              dep-scan
├── node\                      cdxgen
├── bin\                       gitleaks\ and devskim\
├── rules\semgrep\             rule definitions only
├── cache\                     files that the tools write for themselves, and the last dep-scan results
└── reports\                   latest redacted report per project, in JSON
```

The environment variable `PRE_PUSH_SECURITY_HOME` replaces this location. It exists for the tests.

### Setup

`run.sh setup --plan` lists every download and changes nothing. `run.sh setup --apply` is the user's consent to that
list, so it asks no further question. Both stop with code 3 if a mandatory prerequisite is missing.

Bash prints the plan from `tools.json` and the lock files, because there is no Python yet. `--apply` then unpacks Python
in Bash, and the Python code installs the rest, including both venvs. All sizes are measured and kept in `tools.json`.

Each tool, or Python environment, has one folder of its own. It is removed before installing, and again if any step
fails, so a folder is either complete or absent. The other tools are still installed. Anything that could not be
installed is named, and setup ends with code 3, never 0. Without .NET or Node.js, that includes DevSkim or cdxgen: install
what is missing, or block the tool.

Every download is checked before it is used: Python, Gitleaks and DevSkim against `tools.json`, Python and npm packages
against the lock files. DevSkim is installed by `dotnet tool install` from the checked file only, never from nuget.org.
Each tool is then started once, because an antivirus may have removed it. pip, npm and .NET keep their caches in a work
folder that is deleted afterwards, so nothing is left in the user's own folders.

### Damage, repair and uninstall

Each installed folder has a list of its files and their sizes in `manifests\`. Every run compares them, which takes 0.6
seconds for all tools together **(tested)**. Contents are not compared: this finds accidents, such as a file removed by an
antivirus, not an attacker. `run.sh` checks the private Python first, because a damaged one could crash with code 1, which
means "findings".

`run.sh status` shows each tool as installed, missing, outdated, damaged or blocked, and exits 3 if any needs attention.
A tool is outdated when its version, its lock file or, for Python packages, the private Python has changed.

- `setup --repair` and `setup --update` do the same work under the two names people will look for: show the plan, then
  install again whatever is missing, damaged or outdated, and nothing else. They refuse to start on a computer where
  nothing is installed, so that the first installation always goes through `--plan`.
- `uninstall --plan` lists what will be deleted and the repositories whose hooks will stop working, from `hooks.txt`.
  `uninstall --apply` does it. This is in Bash, because Python cannot delete itself and may be the damaged part. Files that
  the skill did not create are kept. `settings.json` is deleted too, and the plan says so.

### The Git hook

`run.sh install-hook` adds the hook to the current repository, and `run.sh remove-hook` removes it. Both are in
`app/hook.py`, and keep `hooks.txt` up to date. Linked worktrees share one hook.

- **The hook finds `run.sh` through `skill.txt`**, which `install-hook` writes. If the skill is no longer there, the push is
  blocked, and the message says what to do. After moving the skill, one `install-hook` from its new folder repairs the hooks
  of every repository. After `uninstall`, each hook must be deleted by hand, as the message explains.
- **Another `pre-push` hook is never overwritten.** The user renames it to `pre-push.next`, then installs again. It runs after
  each check that passes, with the same input. `remove-hook` gives it its name back.
- **Only a file that is exactly ours is replaced or deleted.** One that was edited, or is older, is left alone.
- **The hook goes where Git looks for it**, which depends on `core.hooksPath`. A folder outside the repository is refused,
  because the hook would then run in every repository that uses it.
- **Everything is printed on the error output**, as Git's own messages are. VS Code shows nothing else when a push fails.

### `settings.json`

The user writes this file in the private folder. `scripts/config/settings.work-example.json` is ready to copy for work.

```json
{
  "blocked_tools": ["semgrep", "gitleaks", "dep-scan"],
  "ai_review": "ask",
  "projects": {
    "C:\\Projects\\My App": { "python": "C:\\Environments\\my-app" }
  }
}
```

- `blocked_tools` is required, and may be empty. Blocking a tool also blocks what only that tool uses: the Semgrep rules
  with Semgrep, cdxgen with dep-scan. The private Python cannot be blocked.
- `ai_review` is `on`, `ask` or `off`. It is `ask` when missing.
- `projects` gives the Python environment of each project, with full paths. `run.sh set-python` writes it.
- Without the file, nothing is blocked and the AI review asks first.
- An unknown name, a duplicate or an invalid file stops everything with code 3. Nothing is ignored silently, because a
  misspelt name could otherwise run a tool that is not allowed.

The first plan is shown before there is a Python to read JSON, so `run.sh` reads `blocked_tools` itself and refuses
whatever it cannot read with certainty. The Python code then checks the whole file before it installs or runs anything.
Tools are started only through `run_tool` in `app/programs.py`, which refuses blocked ones.

---

## 4. Tools

| Tool | Version | Licence | Checks | Runs |
|---|---|---|---|---|
| Python (NuGet package `python`) | 3.14.11 | PSF-2.0 | n/a | Runs everything below |
| Gitleaks | 8.30.1 | MIT | Secrets in files and history | Every push |
| Ruff, `S` rules | 0.17.8 | MIT | Python code | Every push |
| Bandit | 1.9.4 | Apache-2.0 | Python code | Every push |
| .NET analyzers | the project's SDK | part of the SDK | C# code | Every push |
| DevSkim | 1.0.103 | MIT | Python and C# code, secrets, our leak rules | Every push |
| Semgrep | 1.190.0 | LGPL-2.1 | Python and C# code | Every push |
| Semgrep rules | commit `58d30412` | Semgrep Rules License | Rules for Semgrep | n/a |
| pip-audit | 2.10.1 | Apache-2.0 | Vulnerable Python packages | Every push |
| `dotnet list package --vulnerable` | the project's SDK | part of the SDK | Vulnerable NuGet packages | Every push |
| dep-scan | 7.0.0 | MIT | Vulnerable packages, and whether your code reaches them | When dependencies change |
| cdxgen | 13.12.0 | Apache-2.0 | Lists packages for dep-scan | With dep-scan |
| AI review | n/a | n/a | Leaks in logs and errors, logic flaws | In the skill only |

### Why several tools overlap

Each misses things the others catch, and any of them may be blocked at work. Duplicates are merged in the report.

### Notes that matter

- **`dotnet list package --vulnerable` exits 0 even when it finds a vulnerable package (tested).** The JSON
  output must be read. Trusting the exit code would be a silent pass.
- **The same command finds nothing, without a word, in three cases (tested):** the project changed since its last restore, no
  source knows about vulnerabilities, or a package comes from a private source. The skill compares what the project needs
  now with what was restored, and looks up where each package came from, in the `.nupkg.metadata` that NuGet keeps with it.
- **Since .NET 10, it restores the project first.** The skill prevents that with `--no-restore`, which .NET 8 does not know,
  so it tries again without the option there.
- **If one source cannot be reached, it gives no results at all (tested),** and the scan is incomplete. A source that is a
  missing folder does not matter.
- **.NET analyzer results come from a build**, written as SARIF, with `-p:AnalysisModeSecurity=All` **(tested)**. Building
  runs the project's own build scripts, so only scan projects you trust. They get the computer's normal `PATH`, because
  they may need any program. Post-build events and packing are turned off.
- **One `ErrorLog` or output folder on the command line would be shared by all projects and frameworks**, which overwrite
  each other. So every project reads a small file of ours, through `CustomBeforeMicrosoftCSharpTargets`, which gives each
  one its own names in a temporary folder. The developer's `bin` and `obj` do not change **(tested)**, with SDK 8 to 11 and
  for console, web and WPF projects. The similar `CustomBeforeMicrosoftCommonTargets` must not be used: the packages for
  Windows App SDK projects need it, and stop the build if anyone else sets it **(tested on a real project)**.
- **A C# project can turn the security rules off without a word (tested)**, with `EnableNETAnalyzers`, `AnalysisLevel` or
  `NoWarn`. The skill overrides the first two. Single rules turned off in `NoWarn` or `.editorconfig` stay off, and the
  summary names them. If a project builds without the rules, the scan is incomplete.
- **Semgrep installs `mcp` 1.29.0, which has five published advisories.** None is described as remote code
  execution, and the skill never starts Semgrep's MCP server. Recheck at each version update.
- **Other advisories accepted on 2027-01-01.** No update corrects them yet, so look again at each version update:
  - `wcmatch` 8.5.2, which Semgrep requires (`~=8.3`): `CVE-2026-132276` and `CVE-2026-141598`. A long file name can make a
    comparison very slow. Semgrep only sees a copy with numbers for names.
  - `orjson` 3.13.0, for dep-scan: `PYSEC-2026-4403` to `4406`, memory errors on hostile data. The latest version has them too.
    It reads the vulnerability database, whose publisher we already trust, and the list of packages that we write.
  - `glob` and `tar`, for cdxgen: three advisories, moderate and low, about ignored folders and unpacking archives. cdxgen only
    reads our own copy of the code.
- **cdxgen needs 84 npm packages, 112 MB to download (tested).** They are locked with hashes, and none has an install
  script; those are disabled anyway. Everything optional is left out except `atom` and the Windows plugins. Without these
  two, cdxgen still lists the packages, but dep-scan cannot tell whether the code reaches them, in Python (`atom`) or C#
  (`dosai`, in the plugins). That is the reason for using dep-scan (D5). With them, the result is the same as with all 179
  packages (510 MB installed instead of 326 MB).
- **The cdxgen plugins also contain `trivy` and `osquery`,** which we do not use and cannot leave out. An antivirus or a
  security team may ask about them.
- **Semgrep writes to `~/.semgrep` and checks for updates online** unless told otherwise. `run_tool` turns both off and
  sends its files to `cache\`.
- **Each of these hid a planted problem from Semgrep, without an error (tested):** a `.semgrepignore` file anywhere in the
  project, a file named `.pyw`, `.csx` or `.PY`, and `--no-rewrite-rule-ids`. With that option, Semgrep drops one of two
  rules that have the same short name, and 22 names are used twice. So the skill gives it a copy of the code with numbered
  names, as for DevSkim, and keeps the long names of the rules. It starts Semgrep inside the folder of the rules, because
  the names would otherwise contain the path of that folder on this computer.
- **Semgrep gets its local rules only, and contacts nobody (tested).** `run_tool` and the options turn off its statistics and
  its check for a new version. No connection was seen during a scan.
- **The folder `generic/secrets` of its rules is not used.** It searches for the same secrets as the skill, but ignores what a
  project allows in its Gitleaks settings, so an accepted example would block again. Rules about style, speed or
  correctness are left out of the results too.
- **Almost half of Semgrep's security rules have a "low" confidence.** They ask for a review, and call any `subprocess.run(x)` an
  error. They are medium at most.
- **pip-audit drops the packages of an included requirements file (`-r other.txt`) without a word, and finds nothing wrong
  with a folder that does not exist (tested).** So `app/python_packages.py` lists the packages itself, gives pip-audit that
  list, and checks that it answers for each one. This sends the name and version of every package to pypi.org, private
  ones included, except the project's own name.
- **DevSkim prints its version on the error output,** and is built for .NET 8 to 10. `run_tool` lets it use a later one.
- **DevSkim skips any folder named `bin`, and files such as `.pyw`, `.pyi` and `.csx`, without a word (tested).** The skill
  gives it a copy of the code instead, in which every file has a number for a name.
- **Many DevSkim rules react to a word, not to its use (tested).** Any mention of `SHA1` is "critical". In 12 well-known
  Python packages, such rules gave about 300 findings that would block. So the rules in `MENTIONS`, in `app/devskim.py`,
  are medium at most, and do not block: Bandit and the .NET analyzers report the real use as high.
- **These DevSkim rules are turned off**, in `TURNED_OFF` in the same file. Four are not about security: TODO comments
  (`DS176209`), any mention of localhost (`DS162092`), the parent class of controllers (`DS184626`) and a date format
  (`DS600100`). The other 21 object to naming any TLS version or elliptic curve, even TLS 1.3. Outdated versions are still
  reported.
- **Our own DevSkim rules, `LEAK101` to `LEAK112`,** report secrets and personal data in log calls, exceptions returned to
  users, detailed error pages, and C# code that accepts any certificate, which `CA5359` misses for `HttpClientHandler`
  **(tested)**. Personal data and the message of an exception (`str(e)`, `ex.Message`) are medium. The
  rest is high, and blocks. They are regular expressions: they see names such as `password`, not where a value comes from.
  In the same packages they reported 10 lines, 2 of them wrongly **(tested)**; one of the two causes is corrected.
  `config/build_devskim_rules.py` writes them, and each one contains its examples, which `devskim verify` checks.
- **dep-scan 7.0.0 was released on 2026-12-25.** Two open bugs (#838, #848) can rate a .NET package your code
  uses as low priority, so its "low" grade never hides a finding. It did so for `Newtonsoft.Json` 12.0.1 **(tested)**. Only
  the severity of the vulnerability decides, and whether your code uses the package is shown beside it.
- **dep-scan gets a copy of the code, with package lists that we write** from the Python environment and the last NuGet
  restore, as for the two other package checks. Reading the project itself would be unsafe: cdxgen runs the Python of an
  active environment, and can install pip there. Also, a `.depscan/decisions.toml` in the project can hide findings.
- **cdxgen loses packages without a word (tested),** so the skill compares its list with ours, and a missing package makes the
  scan incomplete. With several projects, it does not look for `project.assets.json` in `obj`, and keeps only the direct
  packages: 19 of 28 were lost in a real project. In the copy, that file is beside the project file. It always leaves out
  `pip`, `setuptools`, `wheel` and `conda`. pip-audit checks those, and the summary says so.
- **The scan is offline, so no package name leaves the computer (tested).** Private NuGet names are also given to
  `--internal-package-prefix-file`. Only the database is downloaded, from ghcr.io: 200 MB, 2.2 GB unpacked, in
  `cache\dep-scan`. It is updated before a scan when it is over a day old. Without a network, one of up to seven days is
  used, and that is a gap.
- **Only the `research` list of packages shows where Python code uses them (tested).** What dep-scan marks `not_assessed` is
  in the notes. It never makes a finding less serious.
- **dep-scan takes 15 to 50 seconds (tested),** because it reads the code too. See question Q1.
- **Gitleaks ends with 0 and an empty list when Git fails (tested),** for example on a damaged repository. That would be a
  silent pass, so anything on its error output counts as a failure. Its usual exit code for "found", 1, also means that
  it failed, so the skill asks for 10 instead.
- **Gitleaks silently skips a file that it cannot open (tested),** so the skill checks first that each one can be read.
- **Ruff would change the code (tested)** in a project whose settings say `fix = true`, and skips files that the project
  excludes, even when they are named. The skill turns both off. The project's exceptions for some files (`per-file-ignores`)
  are kept.
- **Ruff also reads settings above the repository and in the user's folder (tested).** Code without settings of its own in
  the repository is checked with Ruff's defaults instead. If Ruff refuses the project's settings, for example because they
  require another version, all code is checked without them, and the summary says so.
- **Bandit silently skips any path that contains `.git`, such as `.github/a.py` (tested),** and goes on when one of its own
  rules fails. The skill empties its list of exclusions, and counts anything marked `ERROR` as a failure. Bandit's settings
  in the project (`.bandit`, `[tool.bandit]`) are not used: accept a finding with `# nosec` or in the baseline.
- **Gitleaks gets security patches only.** Its author now works on Betterleaks, which has an open report of
  `betterleaks git` failing on Windows (#388). Each scanner sits behind a small adapter so it can be swapped.

---

## 5. Isolation

Aim: whatever else is installed on the computer, the skill gets the same tools.

### Locked PATH

With fake `sed`, `curl`, `python` and `git` programs placed first in `PATH`:

| Approach | Result **(tested)** |
|---|---|
| Normal `PATH` | The fakes ran |
| Hard-coded full paths | Safe, but `curl` is in `/ucrt64/bin`, not `/usr/bin` or `/mingw64/bin`, on this version of Git |
| **`PATH` locked to Git's own folders** | Real tools ran, and the Python already on the computer was no longer visible |

So `run.sh` finds Git's folders once and sets `PATH` to them alone. In Git Bash, `/` is Git's install folder, so it
looks for `/ucrt64/bin/git`, `/mingw64/bin/git` or `/clangarm64/bin/git`. Asking `git --exec-path` there would have run
a fake `git` from `PATH`. Everything else is called by full path:

- **Unix tools:** mandatory, from Git for Windows only. The list is kept to those actually used: `curl`, `sha256sum`,
  `unzip`, `mkdir`, `mv` and `rm`, for setup. Add to the list in `run.sh` when a script needs another one.
- **Our scanners:** from the private folder.
- **.NET and Node.js:** found once at setup, saved in `state.json`, checked on each run. Both are optional: without
  them `doctor` still exits 0, and names the checks that will not run.

On some computers `bash` starts WSL instead of Git's own Bash. So `SKILL.md` starts `run.sh` through a Git alias given on the
command line: `git -c "alias.pps=!bash '<skill>/scripts/run.sh'" pps scan`. Git runs it with its own Bash, whatever the
`PATH`. The same line works in PowerShell 5 and 7 and in Git Bash, and keeps the exit code **(tested)**. It changes no Git
setting. Git runs it from the top of the repository, so folders must be given as full paths. `OSTYPE` cannot tell the two
apart reliably: this Git reports `cygwin`, not `msys` **(tested)**.

### Clean environment

`PATH` is not the only way in:

- `PYTHONPATH` made Python load a fake `json` module. `python -I` prevented it **(tested)**.
- `BASH_ENV` injected code into both `bash` and `sh` before the script started **(tested)**. Our script cannot
  undo that, so it restarts itself once in a clean environment and never passes the setting on.
- Exported Bash functions can replace any command. `bash -p` ignores them but still passes them on to the programs it
  starts **(tested)**, so they are removed before the restart.

| Cleared | Kept |
|---|---|
| `PYTHONPATH`, `PYTHONHOME`, `PYTHONSTARTUP`, `NODE_OPTIONS`, `BASH_ENV`, `ENV`, `GIT_EXEC_PATH`, exported functions | `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY` |
| `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, once the repository is known | `PIP_INDEX_URL`, `PIP_CERT`, `REQUESTS_CA_BUNDLE`, `SSL_CERT_FILE`, `NODE_EXTRA_CA_CERTS` |

Company proxy, certificate and package-mirror settings are kept because downloads at work may depend on them.

`run.sh` gives the Python code three variables: `PRE_PUSH_SECURITY_HOME` (the private folder),
`PRE_PUSH_SECURITY_REPOSITORY` (the repository's top folder, empty outside one) and `PRE_PUSH_SECURITY_ORIGINAL_PATH`
(used to look for .NET and Node.js, and given to the build of a C# project).

### What this cannot cover

- **Git for Windows** varies by version. We require a minimum version and use basic features only.
- **The .NET SDK** must be the one the project asks for (`global.json`).

### Git Bash details

- `/p:Foo=bar` became `p:Foo=bar` **(tested)**. Always write `-p:`. `run.sh` turns this off for the arguments it passes
  to Python, by setting `MSYS2_ARG_CONV_EXCL`.
- `core.autocrlf` is `true` here, which can break shell scripts. `.gitattributes` forces LF for them.
- The name of a user folder can contain a space. Quote every path, and test with spaces.
- Windows short names (`JOHNDO~1`) break path comparisons. Convert to long paths first.

---

## 6. Python environments

**Two private venvs.** Semgrep needs `jsonschema` 4.25 and dep-scan needs 4.26, so pip refuses to install them
together **(tested)**. Ruff, Bandit, pip-audit and Semgrep do resolve together (89 packages).

**Our own Python, as a precaution.** The skill installs its own Python so that it cannot corrupt one already on the
computer, and so that changes to that one cannot break the skill. It is always called by full path, so another
Python is never picked up by accident.

Setup downloads the Python Software Foundation's `python` package from nuget.org, checks its SHA-256 and unpacks it
into the private folder. It is a plain zip (15 MB): no installer, no administrator rights, no `PATH` or registry
change, and no Python needed beforehand. It created a venv, and Ruff and Bandit installed and started **(tested)**.
It is unpacked in a work folder and moved into place only once the checksum matches, so a failed setup leaves nothing
behind.
`pip` is used rather than `uv`, as in `init-python-project`.

**The project's own environment is asked for, not guessed.** `init-python-project` deliberately creates no
`.venv`; the developer names a dedicated environment. The package check must examine *that*
environment, never ours. The skill asks once per project and saves the answer in `settings.json`, because it is a
path on one machine and must not be committed. `run.sh set-python <environment> [<project folder>]` does that. Without a
folder, the answer is for the whole repository. Until it is given, the scan is incomplete, and says so.

---

## 7. What gets scanned

| Started by | Secrets | Code | Packages |
|---|---|---|---|
| `git push` | The commits being pushed | A clean copy of the pushed commit | The project's environment and lock files |
| The skill | Files on disk, and every commit with `scan --history` | Files on disk, including uncommitted ones | Same |

The distinction matters: if you commit a secret, delete it, and push without committing the deletion, scanning only
your files would miss it.

**The commits of a push** are those the remote does not have, as far as this computer knows from its last fetch or push.
Commits added and then undone within one push are included, because they are still pushed. When pushing to an address
instead of a named remote, the whole history is scanned. A tag that does not point to a commit blocks the push as
"incomplete", because it cannot be scanned.

**Commits are read with fixed Git settings**, in `app/history.py`. Each of these hid a planted secret **(tested)**: a user's
`diff` and `format` settings, a file marked `-diff` in `.gitattributes`, and a merge, for which `git log` shows nothing. So
a merge is compared with what Git would have produced alone, which shows only what was changed by hand. A merge of more
than two branches is compared with each of them, and may report a secret that was already pushed.

**The project's own Gitleaks settings are used**: `.gitleaks.toml`, `.gitleaksignore` and `gitleaks:allow` comments. The
summary says so each time. A push uses the two files as they are in the pushed commit. If several branches are pushed with
different settings, a secret counts unless all of them allow it.

**The clean copy** is made with `git checkout-index` and a separate index, in a temporary folder that is always deleted.
`git archive` is not used, because it leaves out files marked `export-ignore` although they are pushed. Filters, such as
Git LFS, are turned off: they run programs and change the content. If any file cannot be written, the scan is incomplete.
Each pushed branch with new commits gets its own copy.

**Files on disk** leave out what Git ignores, since it is not pushed. So a secret in an ignored `.env` is not reported.

**Projects:** each `.csproj` is one project, and so is each folder with a `pyproject.toml` or `setup.py`. A
`requirements*.txt` counts only if no project is above it. Code outside any project counts as one more, at the top.

**Python code** is checked by Ruff and Bandit. Bandit skips tests, where `assert` and invented passwords are normal, and both
skip virtual environments. Findings hidden by comments (`# noqa`, `# ruff: ignore`, `# nosec`) are counted in the summary.
A `# noqa` that names the security rule, such as `# noqa: S314`, counts for the other tools too, if they report the same problem on
the same statement (D23). The summary and the report list these. A `# noqa` without a name is often about style, so it only counts for
Ruff, and so do all of them where Ruff is blocked. None can accept a secret. Files that are not valid Python, such as templates, and notebooks are listed as gaps.

**DevSkim and Semgrep** read the Python and C# files, including Razor pages, without tests and virtual environments. Findings
hidden by their comments (`DevSkim: ignore`, `nosemgrep`) are counted in the summary.

**Semgrep** also gets every other file of up to 1 MB, for its rules about Dockerfiles, web servers and HTML templates. A rule
that fails to load makes the scan incomplete. A file that it only partly understands is a gap, and so is one on which a rule
takes more than 30 seconds: otherwise one generated file could make every push impossible.

**Python packages** come from the environment chosen for the project. Only its metadata is read, so nothing in it runs or
changes.

- Packages that the project needs to run, directly or not, block. The others are shown in a note. The needs are read from
  `pyproject.toml`, with its extras, and from the `requirements*.txt` beside it. If they cannot be read, as with Poetry or
  `setup.py`, every package in the environment counts.
- **Packages that only developers need do not block**, and dep-scan leaves them out. These are the `[dependency-groups]`, and the
  extras and requirements files with a word such as `dev`, `test`, `lint` or `docs` in their name. A package that the project
  also needs to run still blocks. The risk that remains is an attack on the developer's own computer through such a tool.
- Without an environment, requirements files are used if they pin every package. Unless they have hashes, a gap says that
  indirect packages may be missing from them.
- A required package that is not installed in the environment makes the scan incomplete. Packages that PyPI does not have
  are gaps. A project inside a `tests` folder is skipped, with a note.

C# analysis is the exception. It needs a restored project, so it builds the working folder. If source or project files there
differ from the pushed commit, a gap names them. A project that exists only in the pushed commit makes the scan incomplete.

**C# code** is checked by building every project once, for each of its frameworks, in the Debug configuration.

- Nothing is restored. If a project was never restored or does not build, the scan is incomplete, and the results of the
  others are kept.
- .NET starts in the folder of the nearest `global.json`, so that each project gets the SDK that it asks for.
- Projects for tests are skipped, with a note. They are recognised by a name such as `App.Tests`, or a `tests` folder.
- C# files that no project compiles are listed as a gap. Findings in generated or ignored files are only counted.

**NuGet packages** are those of the last restore in the working folder, including indirect ones. Projects for tests are
skipped here too.

- If a project is not restored, or needs other packages by now, the scan is incomplete. The same goes for
  `packages.config`, which .NET cannot check.
- Packages that do not come from nuget.org are listed as a gap, once for the whole repository. Without nuget.org among the sources, that is all of them.
- .NET asks every source of the project about its packages, so nuget.org also receives the names of private ones.

**dep-scan** runs when a dependency file changed since its last successful run, or when that run is more than seven
days old, since new vulnerabilities appear in unchanged packages. `scan --deep` always runs it. `app/last_run.py` decides.

- The dependency files are those that Python and NuGet read: `pyproject.toml`, requirements and lock files, `*.csproj`,
  `*.props`, `global.json` and the like. Choosing another Python environment, upgrading a package in it, or updating dep-scan or
  the skill counts as a change too. Otherwise, a push would stay blocked after the package is upgraded.
- **When it is skipped, its last results are shown again**, with their date. Otherwise a blocked push would pass the second
  time, and accepted findings would look unused. They are in `cache\dep-scan\results`, not in `state.json`, which setup may
  be writing at the same moment.
- A run that fails or is incomplete deletes the results before it, so the next scan runs it again.

### Our own search for secrets

`app/secret_search.py` searches the same files and commits as Gitleaks, in every scan and push, because **Gitleaks misses
most passwords that a person would choose (tested):** it found none of 300 like a word, a year and a sign. Ours found all
of them. It looks for private keys, connection strings, addresses with a password, passwords next to their name, and the
tokens of AWS, Azure, Google, GitHub, GitLab, NuGet, PyPI, npm, Slack and Stripe. Gitleaks knows many more kinds. Where it
is blocked, the summary always shows that as a gap.

- **Tokens are recognised by their shape**, such as `ghp_`, so hashes and long names do not trigger it. In about 40 MB of
  Python packages, it reported 11 lines wrongly, 5 of them in test files **(tested)**.
- **A value without quotes counts only in settings files**, such as `.env` and `.yml`. In code, it is a variable.
- Placeholders are skipped. So is a password made of letters only, unless it is in a connection string or an address: code
  is full of lines such as `token = "Identifier"`.
- **A secret that both find is shown once**, as Gitleaks describes it, so a finding that was accepted before stays
  accepted. They must overlap in the line: another secret on that line is still reported.
- **What the project allows for Gitleaks is allowed here too**, in `app/allowed.py`: `gitleaks:allow` comments, the lines in
  `.gitleaksignore`, and the lists of `.gitleaks.toml` that apply to every rule. Exceptions for one rule of Gitleaks are not
  used, as our rules are others. Whatever is not understood allows nothing.
- **Passwords in test files do not count if only our search finds them.** They are usually invented, and would block
  constantly. A note names the files. Tokens, keys, connection strings and addresses still count there. Where Gitleaks is
  blocked, these passwords count too, because nothing else looks at them.
- It reads 3 to 15 MB per second **(tested)**, much slower than Gitleaks. After 5 minutes it stops, which is a gap. The scan
  is incomplete only if Gitleaks is blocked.

---

### The AI review

`AI-REVIEW.md` is the checklist. `run.sh review-files` gives the AI its list of files, in `app/review.py`, so that three rules do
not depend on the AI alone:

- **With `ai_review` set to `off`, it names no file.** With `ask`, the AI asks first.
- **Files with a secret are listed apart, not to be opened.** So the command needs a scan that searched every file for secrets,
  and that is newer than the code. Otherwise it ends with code 2.
- **Only what the remote does not have yet** is listed: the commits that are not pushed, and uncommitted files. Tests are left
  out. `--all` lists all code.

Nothing here can prevent an AI program from opening a file by itself. That remains an instruction. In a test, Copilot was told "you may
read the files", opened the one with the secret before it ran `review-files`, and then said that it had left it out. So the
summary of every scan now names these files, because the AI reads it just before it chooses what to open. In four more runs, it
opened none of them.

**Tested** with Claude Code (Sonnet) and Copilot CLI (MAI Code 2 Flash, a small model), on secrets and error details that pass
through another name or a helper, in both languages. The scanners found none of them. Claude Code found all of them in its one
run, and Copilot in each of four runs, once the checklist said to ask every question of every file. With `off`, neither opened a
file. A request for "an AI review" first started Copilot's own code review, so the description of the skill names it.

If Copilot may not open `AI-REVIEW.md`, because the link leads out of the project, it reviews without it, although `SKILL.md`
forbids that, and misses problems. The user must allow that folder.

---

## 8. Results

### Exit codes

| Code | Meaning | Push |
|---|---|---|
| 0 | Passed, or passed with declared gaps | Allowed |
| 1 | Findings that must be fixed | Blocked |
| 2 | Incomplete: a check that should have run did not | Blocked |
| 3 | Setup needed, a prerequisite is missing, or `settings.json` is not valid | Blocked |
| 4 | The skill itself failed | Blocked |

"Declared gaps" are tools blocked in `settings.json`. The push goes through, but the report says
**"passed with gaps"** and lists them every time.

- **Findings come before "incomplete"** when a scan has both, because there is something to fix. The summary shows both.
- **A tool that is missing, outdated or damaged makes the scan incomplete** if the code needs it. So a Python-only project
  does not pass without DevSkim, even on a computer without .NET, unless DevSkim is blocked in `settings.json`. That keeps
  the gap visible.
- A check for a language that the repository does not contain is listed as "not needed".

### Running the checks

`app/checks.py` has the table of checks: when each one is needed, what it needs, and its time limit. `app/scan.py` runs
them in parallel, and `app/report.py` decides the result. Each scanner has an adapter, a function in a file of its own that starts it and
returns findings, problems (the scan is incomplete), gaps (it can still pass) and notes.

- **A crash is told apart from findings in two ways.** The exit code must be one that the tool documents, and its results
  must be valid JSON. The code alone is not enough: a Python program that crashes ends with 1, like a scanner that found
  something.
- **After the time limit, the tool is stopped with every program it started.** Stopping only the first one would leave the
  real scanner running, because the `.exe` files of a Python environment only start another program.
- **The summary and the report** are the only output. The summary removes control characters, so that scanned code cannot
  clear the screen or write a false "PASSED". The report of the previous scan is deleted first, so that it is never taken
  for the result of a scan that stopped early.

### Saved reports

The report of a scan is JSON, and the next scan replaces it. `run.sh save-report`, in `app/saved_report.py`, turns it into a Markdown
file to read and keep: `artifacts\security\pre-push-security.md`, in the folder that the user has open. The owner also uses the skill to
learn, and explanations that exist only in a conversation are lost.

- **The AI writes one after every scan that the user asks for, also when it passes.** It lists what was checked, because "passed" means
  little without that. A push writes none: no AI explains it, and there would be dozens. After a fix, the same report is updated.
- **It must not be committed.** The command first asks Git whether `artifacts` is ignored, which counts every `.gitignore` above, in a
  repository with several projects. If not, it adds `artifacts/` to the `.gitignore` of the open folder. Without one there, or if Git
  already has files in `artifacts`, it changes nothing and warns: the user knows which file is the right one.

- **The facts come from the scan, and the AI only adds the explanations,** in the places marked "To be written". Otherwise it
  could leave a finding out, or change a severity.
- **Findings about the same thing are in one section:** one kind of problem in a file, all possible secrets in a file, or one version
  of a package in all projects. What does not block is grouped over all files.
- **Each section starts with plain words,** from `app/plain_words.py`, and the texts of the tools come after. Rules that are not in
  that file are explained by the AI if they block.
- **There is one report, named after the skill, and it holds the date of the scan.** A new scan replaces it. Saving the same scan again
  does not, because the explanations may be filled in. After a fix, the AI updates the status of each finding in it.
- Text from the scanned code cannot add links, images or titles to it.

### What blocks a push

- Any secret
- Any high or critical finding, in code or packages
- Lower findings are shown but do not block

### Findings

Every scanner returns the same form, defined in `app/findings.py`, which also holds the one table of severities.

- **A word that is not in the table counts as high**, so that a tool update cannot hide a finding.
- **pip-audit gives no grade**, so its findings are high. **Ruff calls everything an error (tested)**, so its findings are
  medium, and Bandit's own grade for the same rule is used when it is higher.
- **Every .NET security warning is high.** The analyzers give SQL injection and a minor remark the same level, so counting
  a warning as medium would let SQL injection through.
- **SQL built from strings is high in Python too**, although Bandit calls it medium, if `app/sql.py` sees it reach a call such as
  `execute`, directly or through a variable of the same function. Otherwise it stays medium. In three sets of installed
  packages, most of the 83 that would block insert the name of a table **(tested)**. Such a name cannot be a parameter: for one that no user can choose, add `# nosec B608` with the reason.
- **The three checks of packages give a vulnerability the same name**, so they become one finding: the GitHub advisory for
  NuGet, the CVE for Python. Accepting it once is enough.
- Ruff's `S324` and Bandit's `B324` are the same rule. On the same line of a file they become one finding.
- **For a statement of several lines, the two often name different ones (tested).** Bandit also gives the first and last
  line of the statement, so a Ruff finding inside them is merged too.
- **`app/topics.py` lists rules of different tools that mean the same**, such as `B324`, `CA5351` and DevSkim's `DS126858`
  for MD5. They are merged like those of Ruff and Bandit. The most serious one gives its name, then the tool that
  understands the code best.
- **The fingerprint** comes from the rule or its topic, the file and the redacted line of code, not the line number. It survives code
  moving up or down. Identical lines in one file are numbered, so accepting one does not accept the others.
- **For Gitleaks, the word that holds the secret is left out of that line.** Gitleaks shows most tokens only as `REDACTED`,
  so the rest of the line is read from the file or the commit. Otherwise, accepting one example token would accept every
  real one of the same kind that is later added to that file.

### Redaction

`run_tool` and `read_report` hide secrets before any other code sees a tool's output, and so do findings and `SkillError`
when they are created. Three details matter:

- Bandit prints the password it found **(tested)**, and other tools repeat a value without the word "password" next to it.
  So a value recognised once in a JSON output is hidden everywhere in it, except in file names and rule names.
- An unexpected error shows its type and place only. Its text could be the secret itself.
- It works by pattern: names such as `password` or `token` followed by a value, and the shape of known tokens. A secret
  with neither, such as the second argument of `login("me", "...")`, is not recognised if a tool prints that line.

### Accepted findings

A project can accept a finding in `.security-baseline.json`, which is committed. Each entry needs a reason and an
expiry date. Without this, one old finding would push people to `git push --no-verify`. A real secret can never be
accepted: it must be revoked.

```json
{
  "accepted": [
    {
      "fingerprint": "copied from the report",
      "reason": "MD5 only names a cache file",
      "expires": "2027-03-31",
      "false_positive": false
    }
  ]
}
```

- `false_positive` may be left out. It must be `true` to accept something that was reported as a secret, for example an
  invented key in a document. The reason must say why.
- The finding is accepted until the end of the day in `expires`. Then it blocks again.
- **A push uses the file in the pushed commit**, not the one on disk. When several branches are pushed, each one must
  accept the finding.
- A file that is not valid accepts nothing, and the scan is incomplete.
- Every summary shows how many findings are accepted. The report lists them with their reasons.
- **Entries that match nothing are listed for removal**, but only if every check that was needed ran: the entry may belong
  to a blocked tool. So they are never listed on a computer with blocked tools. In a push, entries for false positives are
  left out too, because only new commits are searched for secrets.

---

## 9. Work computers

Semgrep's rules repository can trigger an antivirus. The sample was recognised
as [semgrep-rules#4030](https://github.com/semgrep/semgrep-rules/issues/4030), where Microsoft Defender reports
`Backdoor:Python/Reverseshell!AMTB`. According to that report, the file is a working reverse shell used to test a
rule, so the alert is justified even though the file is harmless unless someone runs it.

What follows from that:

- **Rule definitions only.** A sparse, blobless checkout takes the `.yaml` files for Python, C# and generic checks:
  643 files, no test samples, and the flagged file is never downloaded, not even into `.git` **(tested, also at the
  pinned commit)**. A normal clone must never be used.
- **No Git data left behind.** The download is a partial clone, so Git would fetch a missing file if a later command
  asked for it, including the flagged one. Once the files are checked, `.git` is deleted. The 643 rule files remain
  and nothing more can be fetched **(tested)**. The commit number is kept in `state.json`.
- **Checked every time.** Before `.git` is deleted, setup lists the objects that Git really stored. If the flagged file is
  among them, everything is deleted and Semgrep is reported as unavailable. This happens with a server that ignores the
  request to leave file contents out **(tested)**: the file then reaches the disk, compressed, for a moment.
- **The Semgrep program is separate.** The Windows package of 1.190.0 has 183 files, and none is a rule test
  **(tested)**. It does contain `semgrep-core.exe` (246 MB), which another project reported as quarantined by an
  antivirus. Our download method cannot prevent that, so approval at work is still needed.
- **Blocked tools.** `settings.json` lists tools this computer may not use. At work, Semgrep, Gitleaks and dep-scan
  start blocked and are removed from the list as the security team approves them. The command stays the same.
- **A private folder hides nothing.** Installing into a venv neither avoids antivirus nor replaces approval.
- **No exclusions.** The skill never changes antivirus settings or asks the developer to.
- **The AI review is optional.** It sends code to the model, which the employer must allow.

With those three blocked, the remaining cover is Ruff, Bandit, .NET analyzers, DevSkim, both basic package checks,
and our own small secrets script.

---

## 10. How we got here

| # | Decision | Why | Rejected |
|---|---|---|---|
| D1 | Write our own skill | No skill found covers Python and C# with real scanners | .NET agent kit (no Python), awesome-copilot `security-review` (C# not listed, no scanners), Trail of Bits (no NuGet audit), GitHub's plugin (sends content to GitHub), MCP Market "Security Scanner" (JavaScript only, unsafe advice, source gone) |
| D2 | No CodeQL for now | The free licence covers only code under an OSI-approved licence | Running it on private code |
| D3 | Keep Semgrep, rules only | The antivirus alert came from a test sample, not the rules | Dropping Semgrep, cloning the rules |
| D4 | Gitleaks | MIT, one program, rules built in | TruffleHog (AGPL, not found on winget), Betterleaks (Windows issue), detect-secrets (no release since May 2024) |
| D5 | Add dep-scan | Covers PyPI and NuGet, and shows whether your code reaches the flaw | Using it alone: it does not check secrets or general code flaws |
| D6 | One command, no profiles | People skip the slower option | `work` and `full` profiles |
| D7 | Private shared install | Set up once, nothing added to repositories | One venv per project, tools from `PATH` |
| D8 | Two venvs | Semgrep and dep-scan conflict | One venv |
| D9 | Git Bash to start | Git already runs hooks with it, and it avoids PowerShell version differences | PowerShell |
| D10 | Python for the logic | JSON handling and testing | Everything in Bash |
| D11 | Locked `PATH` | Tested against fake programs | Hard-coded full paths |
| D12 | Blocked-tools list per computer | Work rules without a second command | A separate work version |
| D13 | Our own Python, from NuGet | Cannot corrupt, or be broken by, what is already installed; same version everywhere; no installer | Using a Python already on the computer, Python Install Manager (per user only), traditional installer through winget (needs administrator rights to install for all users) |
| D14 | Same structure as SkillsPack, in a separate repository for now | Merging later is copying one folder | Top-level `app/`, `config/`, `references/` and `tests/` folders |
| D15 | Delete `.git` after downloading the Semgrep rules | Removes any way to fetch the flagged file later | Keeping it for easier updates |
| D16 | DevSkim rules that only react to a word, and Semgrep rules with a low confidence, never block | Ordinary code would be blocked constantly | Using the severity that the tools give |
| D17 | Leave out Semgrep's `generic/secrets` rules | They repeat Gitleaks, but ignore the exceptions of the project | Loading all of `generic` |
| D18 | Personal data in logs, and exception messages sent to users, are shown but do not block | Often harmless or intended, unlike passwords in logs and stack traces | Blocking every leak |
| D19 | dep-scan runs inside the push, on a copy with our own package lists | It takes less than a minute, and only when dependencies change. Our lists are complete, and nothing in the project can hide a finding | Running it only on request, letting cdxgen read the project |
| D20 | Our own search for secrets always runs beside Gitleaks | Gitleaks finds almost no password that a person would choose, and few false alarms are added | Using it only where Gitleaks is blocked; adding rules to Gitleaks, which would change what a project's own settings do |
| D21 | In Python, SQL built from strings blocks if it is run | It is one of the main examples of the skill, and it already blocked in C# | Blocking every string that looks like SQL: Bandit also reports text such as "Select the item from ..." |
| D22 | Python packages that only developers need do not block. They are shown in a note | In real projects they gave 62 findings on every push, all from an environment that Esri manages and that the owner cannot upgrade freely. Nobody would leave such a hook on | Blocking on everything; accepting each one in the baseline, every time it expires |
| D23 | A `noqa` comment that names the rule is accepted for every tool | Its author has already looked at the problem. In a real project, such a line was blocked at every push by two other tools | Asking for `nosec` and `nosemgrep` too; accepting a `noqa` without a name |
| D24 | Every scan that the user asks for writes a report in `artifacts\security`, and adds `artifacts/` to the `.gitignore` of the open folder if needed | The owner's projects have this folder, and a report beside the code is easy to find. Asking each time was one question too many | The private folder, which nobody opens; changing a `.gitignore` higher up, which may belong to other projects |

---

## 11. Considered and left out

| Item | Reason | Could return as |
|---|---|---|
| CodeQL | Licence, see D2 | An optional check for projects with an OSI-approved licence |
| ZAP | Tests a running web app; too slow and intrusive before a push | A separate `web-app-scan` skill |
| Burp Suite | The free edition has no scanner | Manual testing only |
| AWS Automated Security Helper | Uses Opengrep, so similar antivirus risk; no C#-specific scanner seen | Source of ideas |
| Pysa, Joern | Extra setup for a quick check | If cross-file analysis becomes a priority |

---

## 12. Rules for the skill itself

Based on the [OWASP Agentic Skills Top 10](https://github.com/OWASP/www-project-agentic-skills-top-10):

| Risk | What we do |
|---|---|
| Over-privileged skills (AST03) | Scan only by default; install and fix only with consent |
| Untrusted instructions (AST05) | Treat scanned code and tool output as data |
| Update drift (AST07) | Pin every version and verify its checksum |
| Poor scanning (AST08) | Combine scanners with AI review, and report every gap |

**Licences:** Semgrep's rules allow internal business use but not redistribution, so they are downloaded and never
committed. Checklists are written from scratch, not copied from the skills we reviewed.

### Scans of the skill itself

On 2027-01-01, the skill was run on its own repository and on SkillsPack, with the whole history. Both pass, and no secret was found.

- **Two real weaknesses were corrected or accepted:** `taskkill` was found through an environment variable, and is now found through
  Windows. The advisories are in [section 4](#4-tools).
- **Examples of bad code** in `config/build_devskim_rules.py` are reported by the rules that they describe. Those that would
  block have a `DevSkim: ignore` comment. `app/topics.py` names old algorithms, and is medium.
- **The rest is medium or low, and is the purpose of the skill:** it starts programs, by full path and without a shell. `csharp_code.py`
  uses Python's XML module only to write. `scan.py` has an `assert` for the type checker, and `semgrep.py` empties
  the variable `SEMGREP_APP_TOKEN`, which Bandit takes for a password.
- **SkillsPack** needs an environment with the packages of the `init-python-project` template. Its files with `{{...}}` are not valid
  Python, and are listed as gaps.

**NVIDIA SkillSpector 2.14.0, with `--no-llm`, gives the skill its worst score: 100, "do not install".** It reacts to words and
calls, and the skill talks about attacks in order to prevent them. Each of its 64 findings was read. None is a hidden
behaviour:

| It reports | In fact |
|---|---|
| Prompt injection | This file quotes "ignore previous instructions" as an example of what not to obey |
| Tool misuse | `git push --no-verify` is named to forbid it. `rm -rf` in `run.sh` deletes only folders of the private folder. `--allow-unsafe` is an option of pip-tools, for maintainers |
| Access to credentials, system prompt leakage | The search for secrets names `.env` files, and a function returns a `Rule` |
| Reading the environment, starting programs, addresses in `tools.json` | Needed to start the scanners and download them. No data is sent there |
| Decisions without a person | Sentences such as "without checking", about the scanned code |
| No declared permissions | Right: `SKILL.md` has no `allowed-tools`. In Claude Code, that would remove questions to the user, not add any |
| Not fully inspected | Limits of the tool on long files. There is no hidden character in any document |
| Vulnerable packages | `glob` and `tar`, above |

Someone who scans this skill before installing it will see that score. SkillSpector runs on Python 3.13, and cannot read eight of our files,
which use the syntax of 3.14. They were converted in a copy, to be inspected too.

---

## 13. Known limits

- `git push --no-verify` skips the hook. GitHub's own checks remain the safety net.
- The hook is local. Each developer installs it once per repository.
- The hook cannot run the AI review, so it finds only obvious leaks in logs and errors.
- The search used when Gitleaks is blocked recognises fewer kinds of secret. See [section 7](#our-own-search-for-secrets).
- A fingerprint does not depend on the value of a secret, because a short password could be guessed from it. So if a false
  positive is accepted, and its value is then replaced with a real secret on the same line, the secret is accepted too,
  until the entry expires. In a push, this also applies to a new line that differs only by its secret, because only new
  commits are searched. The skill finds that line, because it searches the whole file.
- **A real password in a test file can pass.** If Gitleaks does not recognise it, the scan only names the file in a note, and
  does not block. The AI is told to ask before it opens that file. In a test of a whole conversation, Claude Code had printed
  one without asking, when only a note named it.
- Python SQL that is built in one function and run in another is shown, but does not block.
- A password made of letters only is missed in code, and so is one whose name does not say what it is.
- A pattern in the project's `.gitleaks.toml` that takes Python very long to match can hold up the scan.
- Gitleaks does not read UTF-16 files, which Windows PowerShell 5 writes by default **(tested)**, or archives.
- Our leak rules read code only. Of the settings files, Semgrep checks `web.config`, but nothing checks `appsettings.json`.
- C# code inside `#if` is checked only if the Debug configuration compiles it.
- Python code in files without a Python extension is not checked by Ruff and Bandit.
- The content of submodules and of files in Git LFS is not scanned.
- First setup needs the internet, and dep-scan downloads a large database.

## 14. Open questions

| # | Question | Current assumption |
|---|---|---|
| Q1 | Is dep-scan fast enough to run inside a push? | **Decided:** yes, when dependencies change. In real projects: 16 seconds with 2 C# projects, 21 with 5, 50 with 15, and 25 for a Python one. Downloading the database adds 17. When nothing changed, its last results are shown at once. The limit is 15 minutes |
| Q2 | Should medium findings block? | No |
| Q3 | Should SkillsPack get a licence? It is public but has none, so others have no clear right to use it, and CodeQL cannot be used on it | Owner's decision |
| Q4 | Which tools does the work security team approve? | It depends on the computer. `blocked_tools` holds the answer |
| Q6 | Should our own search for secrets run beside Gitleaks, not only where it is blocked? It found all 300 passwords that Gitleaks missed, and reported 11 lines in 36 MB of Python packages | **Decided:** yes, see D20 |
| Q7 | Should SQL built from user input, and `pickle`, block a push in Python too? Bandit calls both medium | **Decided:** the SQL blocks, see D21. `pickle` is only shown |
| Q5 | Should the private folder be outside the user profile? | **Decided:** no, `%LOCALAPPDATA%\pre-push-security` |
