# Security Approval Sheet: pre-push-security

**The request:** allow a developer to run the free tools below on their Windows computer, to find leaked secrets, vulnerable
packages and insecure code **before** the code is pushed to GitHub. Each tool can be approved or refused on its own.

## What it does

- Scans Python and C# code when the developer asks, or before each `git push`. Scanning changes nothing in the project. The assistant then writes a report in its `artifacts` folder,
  and adds that folder to `.gitignore` if needed.
- Installs into one folder, `%LOCALAPPDATA%\pre-push-security`, without administrator rights. It changes no `PATH`, registry key or
  installed program, and adds no service or scheduled task. `uninstall` deletes the folder.
- Uses fixed versions. Every download is compared with a checksum before use, and setup lists them all before it starts.
- Hides secrets in everything it shows and stores.
- Never changes antivirus settings, and never asks the developer to.

**To know:** checking a C# project builds it, which runs the project's own build scripts, as Visual Studio does.

## The tools

| Tool | Version | Publisher | Licence | Source | Without it |
|---|---|---|---|---|---|
| Python | 3.14.11 | Python Software Foundation | PSF-2.0 | nuget.org | **Nothing works.** It is the only one that cannot be refused separately |
| Ruff | 0.17.8 | Astral, now with OpenAI | MIT | pypi.org | Little: Bandit has most of the same rules |
| Bandit | 1.9.4 | PyCQA | Apache-2.0 | pypi.org | The best grading of insecure Python code |
| pip-audit | 2.10.1 | PyPA | Apache-2.0 | pypi.org | Vulnerable Python packages, unless dep-scan is allowed |
| DevSkim | 1.0.103 | Microsoft | MIT | nuget.org | Our rules for secrets and personal data in logs and error pages |
| Gitleaks | 8.30.1 | Gitleaks | MIT | github.com | Most kinds of secret. Our own search always runs too, but knows fewer |
| Semgrep | 1.190.0 | Semgrep | LGPL-2.1-or-later | pypi.org | The widest set of rules for insecure code, and those for web settings and Dockerfiles |
| Semgrep rules | commit `58d30412abfcfc47500ad2c6ffd5915741b18916` | Semgrep | Semgrep Rules License v1.0 | github.com | Same as Semgrep. Used only with it. The licence allows internal use, not redistribution |
| dep-scan | 7.0.0 | OWASP | MIT | pypi.org | Whether the code really uses a vulnerable package |
| cdxgen | 13.12.0 | cdxgen | Apache-2.0 | npmjs.org | Same as dep-scan. Used only with it |

Already on the computer, and only used: Git for Windows, the .NET SDK, and Node.js for dep-scan. The checks of C# code and of NuGet
packages come with the .NET SDK, so they need no approval here.

## What goes over the network

| When | To | What is sent |
|---|---|---|
| Setup only | nuget.org, pypi.org (and files.pythonhosted.org), npmjs.org, github.com | Download requests. Proxy, certificate and pip mirror settings of the computer are respected |
| pip-audit | pypi.org | **The name and version of each Python package of the project, private ones included.** Not the project's own name |
| NuGet check, part of .NET | The NuGet sources of the project | **The names of the packages, private ones included**, to each source |
| dep-scan | ghcr.io | Nothing about the project. It downloads a public database of vulnerabilities, 200 MB, at most once a day |
| Ruff, Bandit, DevSkim, Gitleaks, Semgrep | Nobody | Statistics and version checks are turned off. No connection was seen from Semgrep during a scan |
| AI review, optional | The AI model of the developer's assistant | **The code of the files under review.** The assistant is told not to open files where a secret was found. With `"ai_review": "off"`, it gets no list of files and is told to open none |

The AI assistant also receives the results of a scan, with the secrets hidden, when the developer starts it from there. The
check before a push does not use AI.

## Antivirus alerts to expect

**Semgrep rules.** The public repository of these rules contains `python-reverse-shell.py`, a working reverse shell that serves to
test a rule. Microsoft Defender reports it as `Backdoor:Python/Reverseshell!AMTB`, which is justified:
[semgrep-rules#4030](https://github.com/semgrep/semgrep-rules/issues/4030). **This skill does not download that file:**

1. Git first receives a list of files without their content, then the content of 643 rule definitions (`.yaml`) only.
   Those about reverse shells are left out.
2. Setup then lists what Git really stored. If the file is there, or anything that is not a `.yaml` file, it deletes
   everything and does not use Semgrep. This needs a server that ignores the first step. The file would then be on the disk,
   compressed, for a moment.
3. Git's data is deleted, so that the file cannot be fetched later.

**Programs without a signature.** Of the large programs, only `ruff.exe` (signed by OpenAI) and `osqueryi` (signed by its project) have a
valid signature. An antivirus may question the others: `gitleaks.exe`, `semgrep-core.exe` (247 MB) and the programs of cdxgen.

**cdxgen** comes with programs that this skill does not use and cannot leave out, among them `trivy` and `osquery`.

**Semgrep** installs the Python package `mcp`, whose version has five published advisories. It belongs to a server that the
skill never starts.

**Other known advisories**, which no update corrects yet: `wcmatch` (used by Semgrep), `orjson` (used by dep-scan), and `glob` and
`tar` (used by cdxgen). [`CONTEXT.md`](./CONTEXT.md#4-tools) lists them, and why they matter little here. Checked on 2027-01-01.

## Checksums

SHA-256 of each downloaded file. The Python and npm packages that these tools need are locked with checksums too, in
[`requirements-main.txt`](./scripts/config/requirements-main.txt) (89 packages),
[`requirements-depscan.txt`](./scripts/config/requirements-depscan.txt) (41) and
[`package-lock.json`](./scripts/config/cdxgen/package-lock.json). Full addresses are in [`tools.json`](./scripts/config/tools.json).

| File | SHA-256 |
|---|---|
| `python.3.14.11.nupkg` | `8a4fa1ea5416120d30b6488ac4757cd0ccca3f132e3b7da22d696ccad30090ae` |
| `gitleaks_8.30.1_windows_x64.zip` | `d29144deff3a68aa93ced33dddf84b7fdc26070add4aa0f4513094c8332afc4e` |
| `microsoft.cst.devskim.cli.1.0.103.nupkg` | `ea8c70cca113563919909b64534b6d50f97af4b2941e1ea4bb434db7890a28af` |
| `ruff-0.17.8-py3-none-win_amd64.whl` | `8113402adfdac5d658656755bc8c56f457d28a9396aa6668c97d14df7f6a46d2` |
| `bandit-1.9.4-py3-none-any.whl` | `f89ffa663767f5a0585ea075f01020207e966a9c0f2b9ef56a57c7963a3f6f8e` |
| `pip_audit-2.10.1-py3-none-any.whl` | `99ef3f600a317c1945f1e89e227ef26e1c2d618429b8bd3fa6f4f7c440c4611a` |
| `semgrep-1.190.0-...-win_amd64.whl` | `bf6f2f39523476944e15e40942123b0f172e404ef0e2f9bb28a16adf0c3ff762` |
| `owasp_depscan-7.0.0-py3-none-any.whl` | `f41cf3f5bab167c763bcd2656b3f538b0868d2fbe321f44574c8f24b9a6224b6` |
| `cdxgen-13.12.0.tgz` (SHA-512, as npm gives it) | `Qe42DSI3z9Varcs02iwMW73F2LZRi8G0TdOzvMrYbeFSCrvDZIKJNjqe3JfP2tqUyc7RGQjDl0rCxY+pwUJelA==` |
| Semgrep rules | The commit number above identifies the content |

## Your answer

Please answer for each of these. Until then, the first three stay blocked on the developer's computer: a blocked tool is neither
downloaded nor started, and every result names it as missing.

- [ ] Gitleaks
- [ ] Semgrep, with its rules
- [ ] dep-scan, with cdxgen and its database
- [ ] Python, Ruff, Bandit, pip-audit and DevSkim
- [ ] Sending package names to pypi.org and to the NuGet sources
- [ ] The AI review: on, ask each time, or off
