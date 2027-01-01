#!/bin/bash
# Entry point of the skill. It locks the environment, then hands over to the Python code in app/.
# CONTEXT.md section 5 explains why each step is needed. Exit codes are in section 8.

fail() {
  printf 'pre-push-security: %s\n' "$2" >&2
  exit "$1"
}

# The WSL check comes first and uses only basic shell syntax, because WSL may run this file with another shell.
kernel=""
[ -r /proc/version ] && read -r kernel < /proc/version
case "${WSL_DISTRO_NAME:+microsoft} $kernel" in
  *[Mm]icrosoft*) fail 3 "this does not work under WSL. Start it with Git Bash, from Git for Windows." ;;
esac

# BASH_ENV runs code before this script starts, and that cannot be undone from here. Restart once without it.
# Exported functions are removed too: "bash -p" ignores them, but would still pass them on to other programs.
if [[ ${1-} != --restarted ]]; then
  unset BASH_ENV ENV
  while read -r _ _ name; do
    unset -f "$name"
  done < <(declare -F)
  exec /bin/bash -p "${BASH_SOURCE[0]}" --restarted "$@"
fi
shift
set -u

unset PYTHONPATH PYTHONHOME PYTHONSTARTUP NODE_OPTIONS GIT_EXEC_PATH

# In Git Bash, "/" is Git's own install folder, so these paths cannot lead to another Git. Only one of the first three
# exists, depending on the version of Git and the processor.
original_path=$PATH
export PATH=/ucrt64/bin:/mingw64/bin:/clangarm64/bin:/usr/bin
git=$(type -P git)

# "cd -P" resolves links: the skill is linked into projects, not copied. "pwd -W" gives a long Windows path.
scripts=$(cd -P -- "${BASH_SOURCE[0]%[/\\]*}" && pwd -W) || fail 4 "cannot find the skill's own folder."

private=${PRE_PUSH_SECURITY_HOME:-${LOCALAPPDATA:?}\\pre-push-security}
private=${private//\\//}
if [[ -d $private ]]; then
  private=$(cd -P -- "$private" && pwd -W) || fail 4 "cannot open the private folder: $private"
fi

# Read tools.json into "config", as "name.key". Git Bash has no jq, so this relies on the file keeping one value per line.
declare -A config=()
tools=()
environments=()
load_config() {
  local line section="" entry=""
  while IFS= read -r line; do
    line=${line%$'\r'}
    if [[ $line =~ ^\ {2}\"([^\"]+)\":\ \{ ]]; then
      section=${BASH_REMATCH[1]}
    elif [[ $line =~ ^\ {4}\"([^\"]+)\":\ \{ ]]; then
      entry=${BASH_REMATCH[1]}
      case $section in
        tools) tools+=("$entry") ;;
        environments) environments+=("$entry") ;;
      esac
    elif [[ $line =~ ^\ {6}\"([^\"]+)\":\ \"?([^\",]+) ]]; then
      config[$entry.${BASH_REMATCH[1]}]=${BASH_REMATCH[2]}
    fi
  done < "$scripts/config/tools.json"
}
load_config

config_value() {
  [[ -n ${config[$1.$2]-} ]] || fail 4 "the skill is damaged: $2 of $1 is not in tools.json."
  printf '%s\n' "${config[$1.$2]}"
}

version_at_least() {
  local -a have want
  local i
  IFS=. read -r -a have <<< "$1"
  IFS=. read -r -a want <<< "$2"
  for i in 0 1 2; do
    ((10#${have[i]:-0} > 10#${want[i]:-0})) && return 0
    ((10#${have[i]:-0} < 10#${want[i]:-0})) && return 1
  done
  return 0
}

# Print one prerequisite. Fails unless it is found, works and is recent enough.
report_item() {
  local title=$1 path=$2 output=$3 minimum=$4 needed_for=$5 install=$6 version="" state=found
  [[ $output =~ [0-9]+(\.[0-9]+)+ ]] && version=${BASH_REMATCH[0]}
  if [[ -z $path ]]; then
    state=missing
  elif [[ -z $version ]]; then
    state=broken
  elif ! version_at_least "$version" "$minimum"; then
    state="too old"
  fi
  printf '%-8s %s%s' "$state" "$title" "${version:+ $version}"
  [[ $minimum == 0 ]] || printf ' (needs %s or later)' "$minimum"
  printf '\n'
  [[ -z $path ]] || printf '         path:       %s/%s\n' "$(cd -P -- "${path%/*}" && pwd -W)" "${path##*/}"
  printf '         needed for: %s\n' "$needed_for"
  [[ $state == found ]] && return 0
  printf '         install:    %s\n' "$install"
  return 1
}

report_prerequisite() {
  local minimum needed_for install
  minimum=$(config_value "$1" minimum_version) || exit
  needed_for=$(config_value "$1" needed_for) || exit
  install=$(config_value "$1" install) || exit
  report_item "$2" "$3" "$4" "$minimum" "$needed_for" "$install"
}

# Check what must be on the computer already. Changes nothing.
doctor() {
  local ready=true complete=true tool path output
  output=$([[ -z $git ]] || "$git" --version)
  [[ $output == *windows* ]] || output=""
  report_prerequisite git "Git for Windows" "$git" "$output" || ready=false

  for tool in curl sha256sum unzip mkdir mv rm; do
    path=$(type -P "$tool")
    if [[ $tool == unzip ]]; then
      output=$([[ -z $path ]] || "$path" -v 2> /dev/null)
    else
      output=$([[ -z $path ]] || "$path" --version 2> /dev/null)
    fi
    report_item "$tool" "$path" "$output" 0 "setup" "repair or reinstall Git for Windows, which includes it" ||
      ready=false
  done

  # "--list-sdks" is used because "--version" fails when global.json asks for an SDK that is not installed.
  path=$(PATH=$original_path && type -P dotnet)
  output=$([[ -z $path ]] || "$path" --list-sdks 2> /dev/null)
  report_prerequisite dotnet ".NET SDK" "$path" "${output##*$'\n'}" || complete=false

  path=$(PATH=$original_path && type -P node)
  output=$([[ -z $path ]] || "$path" --version 2> /dev/null)
  report_prerequisite node "Node.js" "$path" "$output" || complete=false

  printf '\n'
  if [[ $ready == false ]]; then
    printf 'Not ready: install what is listed above, then run this again.\n'
    return 3
  elif [[ $complete == false ]]; then
    printf 'Ready, but the checks that need the items above will not run.\n'
  else
    printf 'Ready.\n'
  fi
}

# Read the blocked tools from settings.json, for the plan: there may be no Python yet to read JSON. Anything unclear is
# refused, because ignoring it could install a blocked tool. The Python code checks the whole file afterwards.
declare -A blocked=()
load_blocked_tools() {
  local file=$private/settings.json text="" list item name allowed="" items=()
  local key='"blocked_tools"' pattern='"blocked_tools"[[:space:]]*:[[:space:]]*\[([^]]*)\]'
  [[ -e $file ]] || return 0
  # "read" succeeds only if it meets a NUL byte, as in the UTF-16 files that Windows PowerShell writes.
  { IFS= read -r -d '' text < "$file"; } 2> /dev/null && text=""
  [[ $text =~ $pattern ]] || fail 3 "$file must be UTF-8 JSON with a \"blocked_tools\" list. It may be empty: []"
  list=${BASH_REMATCH[1]//[[:space:]]/}
  [[ ${text/"${BASH_REMATCH[0]}"/} != *"$key"* ]] || fail 3 "$file names \"blocked_tools\" more than once."
  [[ $list =~ ^(\"[^\",]+\"(,\"[^\",]+\")*)?$ ]] || fail 3 "$file: \"blocked_tools\" is not a valid list of names."

  for name in "${tools[@]}"; do
    [[ -n ${config[$name.used_by]-} ]] || allowed+=" $name"
  done
  IFS=, read -r -a items <<< "${list//\"/}"
  for item in "${items[@]}"; do
    [[ "$allowed " == *" $item "* ]] || fail 3 "$file: \"$item\" cannot be blocked. The names are:$allowed"
    blocked[$item]=true
  done
}

# A tool is also blocked when the only tool that uses it is.
is_blocked() {
  [[ -n ${blocked[$1]-} || -n ${blocked[${config[$1.used_by]:-none}]-} ]]
}

megabytes() {
  printf '%s MB' "$((($1 + 999999) / 1000000))"
}

plan_entry() {
  printf '\n%s\n  from: %s\n  size: %s\n  to:   %s\n' "$1" "$2" "$3" "$4"
}

# Ask the Python code what is installed already. Without a working Python, nothing is.
declare -A condition=()
load_conditions() {
  local output line
  python_intact || return 0
  output=$(run_app status)
  [[ -n $output ]] || exit 3
  while IFS= read -r line; do
    [[ ! $line =~ ^([a-z-]+):\ ([a-z]+) ]] || condition[${BASH_REMATCH[1]}]=${BASH_REMATCH[2]}
  done <<< "$output"
}

# Say why something is in the plan, if it is not simply new.
plan_reason() {
  case ${condition[$1]-} in
    damaged) printf ' - damaged, so it is installed again' ;;
    outdated) printf ' - replaces an earlier version' ;;
  esac
}

# List the packages of an npm lock file, without the optional ones, which are not installed.
print_npm_packages() {
  local line name="" version="" count=0 packages=""
  while IFS= read -r line; do
    if [[ $line =~ ^\ {4}\"(.*node_modules/)?([^\"]*)\":\ \{ ]]; then
      name=${BASH_REMATCH[2]}
      version=""
    elif [[ $line =~ ^\ {6}\"version\":\ \"([^\"]+) ]]; then
      version=${BASH_REMATCH[1]}
    elif [[ $line =~ ^\ {6}\"optional\":\ true ]]; then
      version=""
    elif [[ $line =~ ^\ {4}\} && -n $version ]]; then
      packages+=" $name $version,"
      ((count += 1))
    fi
  done < "$1"
  printf '  all %s packages, from npm:%s\n' "$count" "${packages%,}"
}

# List everything that "setup --apply" may download. Changes nothing.
print_plan() {
  local name environment title size bytes total=0 lock line count packages excluded complete reason skipped=""
  printf 'This will be downloaded into %s\n' "$private"
  printf 'Programs already installed on this computer are not changed.\n'
  [[ ! -e $private/state.json || -n ${condition[python]-} ]] ||
    printf 'The private Python must be replaced first. Until then the other tools cannot be checked, so all are listed.\n'

  for name in "${tools[@]}"; do
    if is_blocked "$name"; then
      skipped+=" $name,"
      continue
    fi
    [[ ${config[$name.kind]} != pip ]] || continue
    title="$name ${config[$name.version]} (${config[$name.publisher]}, ${config[$name.license]})"
    bytes=${config[$name.download_bytes]:-${config[$name.size_bytes]}}
    size=$(megabytes "$bytes")
    if [[ ${condition[$name]-} == installed ]]; then
      size="nothing to download, already installed"
      bytes=0
    fi
    ((total += bytes))
    plan_entry "$title$(plan_reason "$name")" "${config[$name.url]}" "$size" "$private/${config[$name.folder]}"
    [[ $bytes == 0 || ${config[$name.kind]} != npm ]] || print_npm_packages "$scripts/config/${config[$name.lock_file]}"
  done

  for environment in "${environments[@]}"; do
    lock=${config[$environment.lock_file]}
    title=""
    bytes=${config[$environment.download_bytes]}
    excluded=" "
    complete=true
    reason=""
    for name in "${tools[@]}"; do
      [[ ${config[$name.lock_file]-} == "$lock" ]] || continue
      if is_blocked "$name"; then
        excluded+="${config[$name.package]} "
        ((bytes -= config[$name.size_bytes]))
      else
        title+=" $name ${config[$name.version]} (${config[$name.publisher]}, ${config[$name.license]}),"
        [[ ${condition[$name]-} == installed ]] || complete=false
        [[ -n $reason ]] || reason=$(plan_reason "$name")
      fi
    done
    [[ -n $title ]] || continue
    title="Python packages for${title%,}$reason"
    if [[ $complete == true ]]; then
      plan_entry "$title" "PyPI" "nothing to download, already installed" "$private/$environment"
      continue
    fi
    count=0
    packages=""
    while IFS= read -r line; do
      [[ $line =~ ^([a-z0-9._-]+)==([^\ ]+) && $excluded != *" ${BASH_REMATCH[1]} "* ]] || continue
      packages+=" ${BASH_REMATCH[1]} ${BASH_REMATCH[2]},"
      ((count += 1))
    done < "$scripts/config/$lock"
    ((total += bytes))
    size="$(megabytes "$bytes"), up to $(megabytes "${config[$environment.installed_bytes]}") once installed"
    plan_entry "$title" "PyPI, or the package mirror set for pip on this computer" "$size" "$private/$environment"
    printf '  all %s packages:%s\n' "$count" "${packages%,}"
  done

  printf '\nTotal to download: about %s.\n' "$(megabytes "$total")"
  is_blocked dep-scan || printf 'dep-scan also downloads its vulnerability database when it first runs: about 200 MB, 2.2 GB once unpacked.\n'
  [[ -z $skipped ]] || printf 'Blocked in %s, so not installed:%s.\n' "$private/settings.json" "${skipped%,}"
}

# Download the pinned Python, check it, then unpack it. Everything happens in a work folder that is always removed, so
# a failure leaves an existing Python as it was.
install_python() {
  local version url expected actual work=$private/setup-tmp
  version=$(config_value python version) || exit
  url=$(config_value python url) || exit
  expected=$(config_value python sha256) || exit
  if python_intact; then
    printf 'Python %s is already installed.\n' "$version"
    return
  fi

  trap 'rm -rf -- "${private:?}/setup-tmp"' EXIT
  rm -rf -- "$work"
  mkdir -p -- "$work" || fail 4 "cannot write to $private"
  printf 'Downloading Python %s...\n' "$version"
  # "--disable" ignores the user's .curlrc. Company proxies often block the certificate revocation check, so it may be
  # skipped: the checksum below is what proves that the file is the right one.
  curl --disable --fail --location --silent --show-error --proto '=https' --ssl-revoke-best-effort \
    --output "$work/python.zip" "$url" || fail 3 "Python could not be downloaded from $url"
  read -r actual _ < <(sha256sum < "$work/python.zip")
  [[ $actual == "$expected" ]] ||
    fail 3 "the downloaded Python was refused: its SHA-256 is ${actual:-unknown}, not $expected."
  unzip -q "$work/python.zip" -d "$work/python" || fail 3 "Python could not be unpacked."
  rm -rf -- "${private:?}/python" "${private:?}/manifests/python.json"
  mv -- "$work/python" "$private/python" || fail 3 "Python could not be moved into $private. Run setup again."
  python_works "$python" "$version" || fail 3 "the private Python does not start. An antivirus may have blocked it."
  "$python" -I -B "$scripts/app/integrity.py" record "$private/python" "$private/manifests/python.json" ||
    fail 3 "the files of the private Python could not be recorded in $private"
  printf 'Installed Python %s.\n' "$version"
}

# "--version" alone would pass with the standard library missing.
python_works() {
  local output
  output=$("$1" -I -B -c 'import platform, ssl, venv; print(platform.python_version())' 2> /dev/null)
  [[ ${output%$'\r'} == "$2" ]]
}

# Also check that no file is missing or changed.
python_intact() {
  python_works "$python" "${config[python.version]}" &&
    "$python" -I -B "$scripts/app/integrity.py" check "$private/python" "$private/manifests/python.json"
}

# Git Bash rewrites arguments that look like Unix paths, such as /p:name=value. Pass them unchanged instead.
run_app() {
  PRE_PUSH_SECURITY_HOME=$private \
    PRE_PUSH_SECURITY_REPOSITORY=$repository \
    PRE_PUSH_SECURITY_FOLDER=$folder \
    PRE_PUSH_SECURITY_ORIGINAL_PATH=$original_path \
    MSYS2_ARG_CONV_EXCL='*' \
    "$python" -I -B "$scripts/app" "$@"
}

# Remove the private folder. This is done here because Python cannot delete itself while it runs, and because it must
# work when Python is damaged. Only what the skill creates is deleted, in case the folder holds anything else.
uninstall() {
  local name line found="" entries=(
    setup-tmp manifests cache reports state.json state.tmp hooks.txt hooks.tmp skill.txt skill.tmp settings.json
  )
  for name in "${tools[@]}"; do
    [[ -z ${config[$name.folder]-} ]] || entries+=("${config[$name.folder]%%/*}")
  done
  entries+=("${environments[@]}")
  for name in "${entries[@]}"; do
    [[ ! -e $private/$name || " $found " == *" $name "* ]] || found+=" $name"
  done
  if [[ -z $found ]]; then
    printf 'Nothing is installed in %s\n' "$private"
    return
  fi
  [[ -e $private/state.json || -d $private/manifests || ${private##*/} == pre-push-security ]] ||
    fail 4 "$private does not look like the folder of this skill, so nothing was deleted."

  printf 'In %s, this %s deleted:%s\n' "$private" "$([[ $1 == --apply ]] && echo is || echo "will be")" "$found"
  [[ ! -e $private/settings.json ]] ||
    printf 'That includes your settings.json. Keep a copy if you need its list of blocked tools again.\n'
  [[ -z $(compgen -G "$private/reports/*/*.md") ]] ||
    printf 'That includes the reports that you saved. Copy those you want to keep from %s/reports\n' "$private"
  if [[ -s $private/hooks.txt ]]; then
    printf 'The pre-push hook of these repositories will stop working, and will block every push until it is removed:\n'
    while IFS= read -r line; do
      line=${line%$'\r'}
      [[ ! -d $line ]] || printf '  %s\n' "$line"
    done < "$private/hooks.txt"
  fi
  if [[ $1 == --plan ]]; then
    printf 'Nothing was changed. Run "uninstall --apply" to do this.\n'
    return
  fi
  for name in $found; do
    rm -rf -- "${private:?}/$name" ||
      fail 3 "$private/$name could not be deleted. Close the programs that use it, then run this again."
  done
  rm -d -- "$private" 2> /dev/null || printf 'The folder itself was kept, because it holds other files.\n'
  printf 'Uninstalled.\n'
}

if [[ ${1-} == doctor ]]; then
  doctor < /dev/null
  exit
fi

if [[ ${1-} == uninstall ]]; then
  [[ $# == 2 && $2 == --@(plan|apply) ]] ||
    fail 4 "use \"uninstall --plan\" to see what will be deleted, then \"uninstall --apply\" to delete it."
  uninstall "$2"
  exit
fi

[[ -n $git ]] || fail 3 "Git for Windows was not found. Install it, then start this with its Git Bash."

# A hook receives GIT_DIR from Git. Use it to find the repository, then drop it so it cannot redirect later commands.
repository=$("$git" rev-parse --show-toplevel 2> /dev/null)
# A Git alias starts at the top of the repository, and GIT_PREFIX says where the user is. It is empty at the top.
folder=$repository/${GIT_PREFIX-$("$git" rev-parse --show-prefix 2> /dev/null)}
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE

python=$private/python/tools/python.exe
if [[ ${1-} == setup ]]; then
  [[ $# == 2 && $2 == --@(plan|apply|repair|update) ]] ||
    fail 4 "use \"setup --plan\" to see what will be installed, then \"setup --apply\" to install it."
  [[ $2 == --@(plan|apply) || -e $private/state.json || -d $private/manifests || -d $private/python ]] ||
    fail 3 "nothing is installed yet. Use \"setup --plan\" to see what will be installed."
  load_blocked_tools
  report=$(doctor < /dev/null) || fail 3 "setup cannot start yet."$'\n'"$report"
  if [[ $2 != --apply ]]; then
    [[ $report == *$'\n'Ready. ]] || printf '%s\n\n' "$report"
    load_conditions
    print_plan
    [[ $2 != --plan ]] || exit 0
    printf '\n'
  fi
  install_python
fi

[[ -x $python ]] || fail 3 "setup is needed: the private Python is not installed in $private"
python_intact ||
  fail 3 "the private Python is damaged, or is not the version this skill needs. Run \"setup --repair\"."
[[ -f $scripts/app/__main__.py ]] || fail 4 "the skill is damaged: $scripts/app is missing."

run_app "$@"
status=$?
((status <= 4)) || fail 4 "the Python code stopped unexpectedly (code $status)."
exit "$status"
