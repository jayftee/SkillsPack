# pre-push-security

A skill for GitHub Copilot and Claude Code that finds security problems in Python and C# code **on your computer,
before you push to GitHub**. It looks for secrets, vulnerable packages, insecure code, and sensitive data leaking
through logs and error messages.

It runs on Windows, and needs Git for Windows. It does not replace GitHub's own checks: it finds most problems earlier, before
anyone else can see them.

**Status:** it works, and is still being tested in daily use. The reasons behind it are in [CONTEXT.md](./CONTEXT.md).

[Semgrep and antivirus alerts](#read-this-first-semgrep-and-antivirus-alerts) ·
[Install](#install) · [Use](#use) · [Settings](#settings) · [Dependencies](#dependencies) · [Remove](#remove)

## Read this first: Semgrep and antivirus alerts

**What can happen.** Semgrep's public rules repository contains sample files used to test its rules. One of them,
`python-reverse-shell.py`, is a working reverse shell: a program that gives someone else remote control of a computer.
Microsoft Defender reports it as `Backdoor:Python/Reverseshell!AMTB`
([semgrep-rules#4030](https://github.com/semgrep/semgrep-rules/issues/4030)). Downloading the whole repository is enough
to set off an alert, even though nothing runs the file.

**What we do about it.** This skill never downloads that file:

1. It downloads only the rule definitions (`.yaml` files) for Python, C# and generic checks. Test samples are left out.
2. It also leaves out the rules about reverse shells, in case an antivirus reacts to their text.
3. It uses one fixed version of the rules, so their content cannot change unexpectedly.
4. It checks the result. If that file was received, or anything other than a `.yaml` file, it deletes the folder and does not
   use Semgrep. The report then says that this check is missing.
5. It deletes the download's Git data, so the missing files cannot be fetched later by accident.

**What we give up.** Semgrep will not detect reverse shells in your code. That is a fair trade for checking your own work.

**What we do not do.** We never change antivirus settings, add exclusions or hide files. The Semgrep program itself
contains none of these samples, but an antivirus could still object to it. On a work computer, ask your security team
first: [SECURITY-TEAM.md](./SECURITY-TEAM.md) is written for them. Semgrep can be
blocked in the [settings](#settings), and everything else keeps working.

**Please do not run `git clone` on `semgrep-rules` yourself** on a protected computer. That is what triggers the alert.

## Install

### 1. Get the skill

```powershell
git clone https://github.com/jayftee/SkillsPack.git C:\Tools\SkillsPack
```

SkillsPack is the collection that this skill is part of. Any folder will do, if its path has no apostrophe. Keep the folder: the skill runs from there.

### 2. Link it, so that your AI assistant finds it

Link the folder instead of copying it, so that there is only one version. Choose where, then run the command in PowerShell:

| For | Folder of the link |
|---|---|
| Claude Code, in all your projects | `$HOME\.claude\skills` |
| Copilot, in all your projects | `$HOME\.copilot\skills` or `$HOME\.agents\skills` |
| Claude Code and Copilot, in one project | `.claude\skills`, inside the project |

```powershell
$folder = "$HOME\.claude\skills"
New-Item -ItemType Directory -Force $folder
New-Item -ItemType SymbolicLink -Path "$folder\pre-push-security" -Target "C:\Tools\SkillsPack\skills\in-progress\pre-push-security"
```

If Windows refuses, write `Junction` instead of `SymbolicLink`. It works the same here, and needs neither Developer Mode nor
an administrator. Then restart Claude Code or Copilot. In a project, add the link to `.gitignore`: it is for your computer only.

Copilot may ask for permission to read the folder of the skill, because the link leads out of your project. Accept: without it,
the AI review misses problems.

### 3. On a work computer, block what is not approved yet

Do this **before** the next step. Send [SECURITY-TEAM.md](./SECURITY-TEAM.md) to your
security team, and block the tools that they have not approved:

```powershell
New-Item -ItemType Directory -Force "$env:LOCALAPPDATA\pre-push-security"
Copy-Item "C:\Tools\SkillsPack\skills\in-progress\pre-push-security\scripts\config\settings.work-example.json" "$env:LOCALAPPDATA\pre-push-security\settings.json"
```

When a tool is approved, remove it from `blocked_tools` in that file, and ask the assistant to set up the skill again.

### 4. Set it up

Open one of your projects in Claude Code or Copilot, and ask:

> Scan my code before I push.

The first time, the assistant shows what will be installed and asks for your agreement. It downloads about 300 MB, which takes
two or three minutes, and dep-scan later adds a database of 200 MB (2.2 GB once unpacked).

## Use

Ask in your own words, for example:

- "Scan my code before I push." "Is there a password in my Git history?" "Are my packages safe?"
- "Do a security review of my changes." The AI then also looks for what scanners cannot see. It asks before it reads your code.
- "Check every push from this repository." This adds a Git hook, which blocks a push when it finds something serious.

The assistant explains the results, proposes fixes, and changes only what you approve. After every scan, also one that
passes, it writes a report: what was checked and found, why it matters, what the fix looks like, and what became of it. For Python, it
asks once which environment the project uses.

The report is `artifacts\security\pre-push-security.md`, in the folder that you have open. The next scan replaces it, so copy one that
you want to keep. It lists weaknesses, so it should not be committed. If Git does not
ignore `artifacts` yet, the skill adds it to the `.gitignore` of that folder. If there is none, for example because it is higher up, the
skill warns you, and you choose where to add `artifacts/`. Pushes that the hook checks write no report.

### What the result means

| Result | Meaning | Is the push blocked? |
|---|---|---|
| Passed | Every check ran, and found nothing serious | No |
| Passed with gaps | The same, but something could not be checked here. The gaps are listed every time | No |
| Not passed | A secret, or a high or critical finding | Yes |
| Incomplete | A check that should have run did not | Yes |

Medium and low findings are shown, and never block. To accept a finding, ask the assistant: it writes the reason and an
expiry date in `.security-baseline.json`, in your project. A real secret cannot be accepted. Revoke it.

### Scanning code you didn't write

An AI assistant reads instructions from the folder where it starts, such as `CLAUDE.md`. In your own projects, that helps. In
a stranger's repository, such a file could try to steer the assistant. So for code that you don't trust:

- **Start the assistant in an empty folder,** and name the project: "Use pre-push-security to scan `C:\Downloads\SomeProject`."
- **Say no to the AI review.** The scanners use no AI, so text in the code cannot talk them out of a finding. An assistant that reads
  the code is told never to follow instructions in it, but that is not a guarantee.
- **Do not scan C# projects.** Checking them means building them, which runs the project's own build scripts on your computer.

### Without an AI assistant

Give the skill a short name once. This works in PowerShell and in Git Bash:

```powershell
git config --global alias.pps "!bash 'C:/Tools/SkillsPack/skills/in-progress/pre-push-security/scripts/run.sh'"
```

Then, in any repository:

| Command | What it does |
|---|---|
| `git pps doctor` | Shows what is missing on the computer |
| `git pps setup --plan`, then `git pps setup --apply` | Shows what will be installed, then installs it |
| `git pps setup --repair` | Installs again what is missing, damaged or outdated |
| `git pps status` | Shows the state of each tool |
| `git pps scan` | Checks the files on disk. Add `--history` for secrets in every commit, or `--deep` to force dep-scan |
| `git pps save-report` | Writes the last result to `artifacts\security\pre-push-security.md`, without the explanations of the AI |
| `git pps set-python "C:\path\of\environment"` | Says which Python environment the repository uses |
| `git pps install-hook`, `git pps remove-hook` | Checks every push from this repository, or stops |

**If the repository already has a `pre-push` hook**, for example from Git LFS, it is not replaced. Rename `pre-push` to
`pre-push.next` in `.git\hooks`, then run `install-hook` again. Both will run.

**If you move the folder of the skill**, pushes are blocked until you correct the link and the short name, then run
`install-hook` once, in any repository that uses the hook.

## Settings

`%LOCALAPPDATA%\pre-push-security\settings.json` holds the choices for this computer. Without it, nothing is blocked.

```json
{
  "blocked_tools": ["semgrep"],
  "ai_review": "ask"
}
```

- `blocked_tools`: tools that are neither installed nor started. Every result names them as gaps.
- `ai_review`: whether the AI may read your code to review it. `on`, `ask` (each time) or `off`.

The code under review is sent to the AI model. Files where a secret was found are left out.

## Dependencies

As a precaution, the skill installs its own copies in a private folder, `%LOCALAPPDATA%\pre-push-security`. It does not
change what is already on your computer or your `PATH`. Versions and checksums are fixed in
[tools.json](./scripts/config/tools.json). Nothing is installed until you agree.

### You need to have

| Program | Needed for | What we do |
|---|---|---|
| Git for Windows 2.45.1 or later | Everything | Use only the Unix commands in Git's own folders, so other programs with the same names are never picked up |
| .NET SDK 8 or later | C# projects and DevSkim | Use the version your project asks for. Never install or change it |
| Node.js 24 or later | dep-scan only | Use it by full path. Never install or change it |

### The skill installs

| Program | Used for | Special handling |
|---|---|---|
| Python | Running the skill | Our own copy, unpacked from the official NuGet package. No installer. Other Pythons are ignored |
| Ruff | Python code | Security rules only |
| Bandit | Python code | None |
| pip-audit | Python packages | Checks your project's environment, never the skill's own. Sends the names and versions of its packages to pypi.org, private ones included |
| Semgrep | Python and C# code | Usage reporting and version checks turned off. Uses local rules only |
| Semgrep rules | Used by Semgrep | **Rule definitions only, see above.** Their licence does not allow redistribution, so they are downloaded and never included here |
| Gitleaks | Secrets, including Git history | Our own search runs beside it, for ordinary passwords that it misses. Secret values are hidden in all output. An older version was [flagged by some antivirus engines](https://github.com/gitleaks/gitleaks/issues/906), so ask first at work |
| DevSkim | Python and C# code, secrets | We add our own rules for leaks in logs and error messages |
| dep-scan | Whether your code uses the vulnerable part of a package | Kept in its own environment, because it conflicts with Semgrep. Works offline once its database is there, so no package name is sent out |
| cdxgen | Lists packages for dep-scan | Kept in the private folder, not installed globally |

Any of the programs the skill installs, except Python, can be blocked on a computer where it is not allowed. The report
then lists the missing check every time, so a gap is never mistaken for a pass.

C# code and NuGet packages are checked by the .NET SDK itself. It asks each NuGet source of the project about its packages, so
nuget.org also receives the names of private ones.

## Remove

1. Ask the assistant to remove the hook in each repository that has it, or run `git pps remove-hook` there. A hook that is left
   behind blocks every push, and says how to delete it.
2. Ask it to uninstall the skill, or run `git pps uninstall --plan`, then `git pps uninstall --apply`. This deletes the private
   folder, with your `settings.json`. Reports in your projects stay.
3. Delete the link, and the short name: `git config --global --unset alias.pps`. To delete a link, use
   `(Get-Item "<folder>\pre-push-security").Delete()`, which leaves the skill itself alone.
