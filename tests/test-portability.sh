#!/usr/bin/env bash
# Validate the provider-neutral lifecycle core and its host adapters.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT"
source "$ROOT/scripts/python-env.sh"

fail() {
  echo "portability: $*" >&2
  exit 1
}

test -f AGENTS.md || fail "missing root AGENTS.md"
tr -d '\r' < CLAUDE.md | grep -qx '@AGENTS.md' \
  || fail "CLAUDE.md must import shared AGENTS.md instructions"
test -f docs/codex-onboarding.md || fail "missing Codex onboarding guide"
test -f state/current-log.md || fail "missing current.md history seed"

skills=(context-setup context-start context-update context-end)
commands=(setup start update end)
aliases=(setup start update end)

for index in "${!skills[@]}"; do
  skill="${skills[$index]}"
  command="${commands[$index]}"
  skill_file=".agents/skills/$skill/SKILL.md"
  metadata_file=".agents/skills/$skill/agents/openai.yaml"
  command_file=".claude/commands/$command.md"

  test -f "$skill_file" || fail "missing $skill_file"
  test -f "$metadata_file" || fail "missing $metadata_file"
  test -f "$command_file" || fail "missing $command_file"

  tr -d '\r' < "$skill_file" | grep -qx "name: $skill" || fail "$skill_file name does not match its directory"
  "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py "$metadata_file" "$skill" || fail "$metadata_file failed schema validation"
  grep -Fq ".agents/skills/$skill/SKILL.md" "$command_file" || fail "$command_file does not route to $skill"
  "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py --command "$command_file" "$command" || fail "$command_file failed frontmatter validation"

  lines=$(wc -l < "$skill_file")
  [ "$lines" -le 180 ] || fail "$skill_file is too long to remain a focused workflow core"

  if grep -Eiq '(mcp__|allowed-tools|~/.claude|\.claude/|claude code|codex|gemini)' "$skill_file"; then
    fail "$skill_file contains a provider-specific adapter detail"
  fi
done

for index in "${!aliases[@]}"; do
  alias_name="${aliases[$index]}"
  core_name="${skills[$index]}"
  alias_file=".agents/skills/$alias_name/SKILL.md"
  metadata_file=".agents/skills/$alias_name/agents/openai.yaml"

  test -f "$alias_file" || fail "missing $alias_file"
  test -f "$metadata_file" || fail "missing $metadata_file"
  tr -d '\r' < "$alias_file" | grep -qx "name: $alias_name" || fail "$alias_file name does not match its directory"
  grep -Fq "../$core_name/SKILL.md" "$alias_file" || fail "$alias_file does not route to $core_name"
  "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py "$metadata_file" "$alias_name" || fail "$metadata_file failed schema validation"
  [ "$(wc -l < "$alias_file")" -le 15 ] || fail "$alias_file is no longer a thin alias"
done

for command in "${commands[@]}"; do
  lines=$(wc -l < ".claude/commands/$command.md")
  [ "$lines" -le 40 ] || fail ".claude/commands/$command.md is no longer a thin adapter"
done

side_effecting_commands=(
  capture content-shipped dream dream-apply migrate-gemini mine-gemini-workflows
  reconcile recover setup today update end
)
for command in "${side_effecting_commands[@]}"; do
  "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py --command ".claude/commands/$command.md" "$command" \
    || fail ".claude/commands/$command.md failed strict side-effecting frontmatter validation"
done

tr -d '\r' < .claude/commands/clean-ai-writing.md | grep -qx 'allowed-tools: "Read"' \
  || fail "clean-ai-writing must remain read-only when it is model-invocable"
tr -d '\r' < .claude/commands/find-context.md | grep -qx 'allowed-tools: "Read, Glob, Grep"' \
  || fail "find-context must not pre-approve Bash when it is model-invocable"

for skill in "${skills[@]}"; do
  grep -Fq "\$$skill" AGENTS.md || fail "AGENTS.md does not route to \$$skill"
done

for alias_name in "${aliases[@]}"; do
  grep -Fq "\$$alias_name" AGENTS.md || fail "AGENTS.md does not route to \$$alias_name"
done

portable_skill_roots=(.agents/skills)
if [ -d projects/example-musician/workflow-examples ]; then
  portable_skill_roots+=(projects/example-musician/workflow-examples)
fi
while IFS= read -r portable_skill; do
  frontmatter=$(awk '
    NR == 1 && $0 == "---" { inside = 1; next }
    inside && $0 == "---" { exit }
    inside { print }
  ' "$portable_skill")
  if grep -Eq '^(requires|allowed-tools):' <<<"$frontmatter"; then
    fail "$portable_skill puts nonstandard dependencies or host permissions in portable frontmatter"
  fi
done < <(find "${portable_skill_roots[@]}" -name SKILL.md -type f | sort)

test ! -d projects/example-musician/skills || fail "example project still presents a nested skills directory as discoverable"

[ "$(wc -l < AGENTS.md)" -le 100 ] || fail "AGENTS.md should stay under 100 lines"
grep -Fq 'repository hooks' docs/codex-onboarding.md || fail "Codex guide must describe repository hooks"
grep -Fq 'Native memory' docs/codex-onboarding.md || fail "Codex guide must disclose the native-memory boundary"
grep -Fq '/import' docs/codex-onboarding.md || fail "Codex guide must explain optional import"

grep -Fq '`.codex` layer is trusted' docs/codex-onboarding.md || fail "Codex guide must describe project trust"

setup_skill=.agents/skills/context-setup/SKILL.md
storage_line=$(grep -n 'Confirm storage and audience' "$setup_skill" | cut -d: -f1)
source_line=$(grep -n 'Choose and inspect the starting point' "$setup_skill" | cut -d: -f1)
test -n "$storage_line" && test -n "$source_line" && test "$storage_line" -lt "$source_line" \
  || fail "portable setup does not confirm storage before reading or collecting context"
grep -Fq 'does not erase git history' "$setup_skill" \
  || fail "portable setup omits git-history retention disclosure"
grep -Fq 'explicitly confirms the audience' "$setup_skill" \
  || fail "portable setup does not require audience confirmation"
grep -Fq 'auto-memory is enabled by default' .claude/commands/setup.md \
  || fail "Claude setup adapter omits the host auto-memory default"
grep -Fq '/memory' .claude/commands/setup.md \
  || fail "Claude setup adapter omits memory inspection"
grep -Fq 'autoMemoryEnabled: false' .claude/commands/setup.md \
  || fail "Claude setup adapter omits the auto-memory opt-out"

portability_tmp_parent=""
wsl_drive_tmp=""
if command -v cygpath >/dev/null 2>&1; then
  # Managed Windows workspaces may deny writes to the user's native temp tree.
  # Keep Git-Bash fixtures in ignored repository-local state and retain the
  # shell-native path spelling for mkdir/tar/rm.
  portability_tmp_parent="$ROOT/.context-os/portability-tests"
  mkdir -p "$portability_tmp_parent"
  portability_tmp=$(mktemp -d "$portability_tmp_parent/run.XXXXXX")
  case "$portability_tmp" in
    "$portability_tmp_parent"/run.*) ;;
    *) fail "Windows portability temp escaped its repository-local parent" ;;
  esac
else
  portability_tmp=$(mktemp -d)
fi
cleanup_portability_tmp() {
  rm -rf -- "$portability_tmp"
  if [ -n "$wsl_drive_tmp" ]; then
    rm -rf -- "$wsl_drive_tmp"
    if [ "$drive_test_parent" = "$ROOT/.context-os/portability-tests" ]; then
      rmdir "$drive_test_parent" 2>/dev/null || true
    fi
  fi
  if [ -n "$portability_tmp_parent" ]; then
    rmdir "$portability_tmp_parent" 2>/dev/null || true
    rmdir "$ROOT/.context-os" 2>/dev/null || true
  fi
}
trap cleanup_portability_tmp EXIT

# Windows commonly exposes Python 3 as `python` without a usable `python3`.
# Exercise that fallback with an isolated PATH so a host python3 cannot mask it.
python_fallback_bin="$portability_tmp/python-fallback-bin"
mkdir -p "$python_fallback_bin"
python_fallback_path="$python_fallback_bin"
if command -v cygpath >/dev/null 2>&1; then
  python_fallback_path=$(cygpath -u "$python_fallback_bin")
fi
resolved_bash=${BASH:?}
resolved_python=$(command -v "$CONTEXTOS_PYTHON_CMD")
resolver_tool_path=$PATH

case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*)
    if command -v cygpath >/dev/null 2>&1 &&
      [ "$("$CONTEXTOS_PYTHON_CMD" -c 'import sys; print(sys.platform)')" = win32 ]; then
      lifecycle_fixture="$portability_tmp/lifecycle path conversion"
      mkdir -p "$lifecycle_fixture/scripts" "$lifecycle_fixture/state"
      cp -R "$ROOT/contextos" "$lifecycle_fixture/contextos"
      cp "$ROOT/AGENTS.md" "$lifecycle_fixture/AGENTS.md"
      cp "$ROOT/scripts/contextos.sh" "$ROOT/scripts/python-env.sh" "$lifecycle_fixture/scripts/"
      : > "$lifecycle_fixture/state/current.md"
      for conversion_setting in MSYS_NO_PATHCONV MSYS2_ARG_CONV_EXCL; do
        if [ "$conversion_setting" = MSYS_NO_PATHCONV ]; then
          lifecycle_output=$(cd "$lifecycle_fixture" &&
            env -u MSYS2_ARG_CONV_EXCL MSYS_NO_PATHCONV=1 CONTEXTOS_PYTHON="$resolved_python" \
              "$resolved_bash" scripts/contextos.sh start) \
            || fail "lifecycle start failed with MSYS_NO_PATHCONV=1"
        else
          lifecycle_output=$(cd "$lifecycle_fixture" &&
            env -u MSYS_NO_PATHCONV MSYS2_ARG_CONV_EXCL='*' CONTEXTOS_PYTHON="$resolved_python" \
              "$resolved_bash" scripts/contextos.sh start) \
            || fail "lifecycle start failed with MSYS2_ARG_CONV_EXCL=*"
        fi
        printf '%s' "$lifecycle_output" | "$CONTEXTOS_PYTHON_CMD" -c \
          'import json, sys; report = json.load(sys.stdin); assert report["schema_version"] >= 1 and isinstance(report["state"], dict)' \
          || fail "lifecycle start returned invalid JSON with $conversion_setting"
      done
    else
      echo "portability: skipping disabled MSYS conversion test (native Windows Python and cygpath required)"
    fi
    ;;
  *) echo "portability: skipping disabled MSYS conversion test (MSYS or Cygwin required)" ;;
esac

reported_platform=$(
  "$resolved_bash" -c 'source "$1"; printf "%s" "$CONTEXTOS_PYTHON_PLATFORM"' _ "$ROOT/scripts/python-env.sh"
)
actual_platform=$("$CONTEXTOS_PYTHON_CMD" -c 'import sys; sys.stdout.write(sys.platform)')
[ "$reported_platform" = "$actual_platform" ] \
  || fail "Python resolver did not export the interpreter platform"

case "$(uname -s)" in
  Linux)
    fake_wsl_bin="$portability_tmp/fake-wsl-bin"
    mkdir -p "$fake_wsl_bin"
    printf '#!%s\n' "$resolved_bash" > "$fake_wsl_bin/wslpath"
    cat >> "$fake_wsl_bin/wslpath" <<'SH'
printf '%s\n' 'C:\converted\path'
SH
    chmod +x "$fake_wsl_bin/wslpath"
    passthrough_path=$(PATH="$fake_wsl_bin:$PATH" WSL_DISTRO_NAME=Test \
      "$resolved_bash" -c 'source "$1"; CONTEXTOS_PYTHON_PLATFORM=linux; contextos_python_path /tmp/example' \
      _ "$ROOT/scripts/python-env.sh")
    [ "$passthrough_path" = /tmp/example ] \
      || fail "Linux Python path changed in a simulated WSL shell"
    converted_path=$(PATH="$fake_wsl_bin:$PATH" WSL_DISTRO_NAME=Test \
      "$resolved_bash" -c 'source "$1"; CONTEXTOS_PYTHON_PLATFORM=win32; contextos_python_path /tmp/example' \
      _ "$ROOT/scripts/python-env.sh")
    [ "$converted_path" = 'C:\converted\path' ] \
      || fail "WSL path conversion did not use wslpath"
    printf '#!%s\nexit 7\n' "$resolved_bash" > "$fake_wsl_bin/wslpath"
    conversion_error=$(PATH="$fake_wsl_bin:$PATH" WSL_DISTRO_NAME=Test \
      "$resolved_bash" -c 'source "$1"; CONTEXTOS_PYTHON_PLATFORM=win32; contextos_python_path /tmp/example' \
      _ "$ROOT/scripts/python-env.sh" 2>&1) && fail "failed wslpath conversion passed"
    [ "$conversion_error" = 'contextos_python_path: wslpath -w failed for /tmp/example' ] \
      || fail "failed wslpath conversion lacked a one-line path diagnostic"
    printf '#!%s\nexit 0\n' "$resolved_bash" > "$fake_wsl_bin/wslpath"
    conversion_error=$(PATH="$fake_wsl_bin:$PATH" WSL_DISTRO_NAME=Test \
      "$resolved_bash" -c 'source "$1"; CONTEXTOS_PYTHON_PLATFORM=win32; contextos_python_path /tmp/example' \
      _ "$ROOT/scripts/python-env.sh" 2>&1) && fail "empty wslpath conversion passed"
    [ "$conversion_error" = 'contextos_python_path: wslpath -w failed for /tmp/example' ] \
      || fail "empty wslpath conversion lacked a one-line path diagnostic"
    wslenv_value=$(WSL_DISTRO_NAME=Test WSLENV='PYTHONIOENCODING/u:OTHER/p:CONTEXTOS_CONTEXT_ROOT' \
      "$resolved_bash" -c 'source "$1"; printf "%s" "$WSLENV"' _ "$ROOT/scripts/python-env.sh")
    [ "$wslenv_value" = 'OTHER/p:PYTHONIOENCODING:PYTHONDONTWRITEBYTECODE:CONTEXTOS_CONTEXT_ROOT/p:CONTEXTOS_WORKING_ROOT/p' ] \
      || fail "WSL did not forward Python and kernel settings through WSLENV: $wslenv_value"
    printf '#!%s\nprintf "W:%%s\\n" "$2"\n' "$resolved_bash" > "$fake_wsl_bin/wslpath"
    chmod +x "$fake_wsl_bin/wslpath"
    mkdir -p "$portability_tmp/arg-dir"
    converted_args=$(PATH="$fake_wsl_bin:$PATH" WSL_DISTRO_NAME=Test "$resolved_bash" -c \
      'source "$1"; CONTEXTOS_PYTHON_PLATFORM=win32; contextos_python_args "$2" "--root=$2" --input "$2/new.json" relative/path "/no/such/place/anywhere" --message /note "--message=$2" /note text --runtime=generic "$2" -- "$2"; printf "%s|" "${CONTEXTOS_PYTHON_ARGS[@]}"' \
      _ "$ROOT/scripts/python-env.sh" "$portability_tmp/arg-dir")
    [ "$converted_args" = "W:$portability_tmp/arg-dir|--root=W:$portability_tmp/arg-dir|--input|W:$portability_tmp/arg-dir/new.json|relative/path|/no/such/place/anywhere|--message|/note|--message=$portability_tmp/arg-dir|/note|text|--runtime=generic|W:$portability_tmp/arg-dir|--|W:$portability_tmp/arg-dir|" ] \
      || fail "WSL argument conversion changed the wrong arguments: $converted_args"
    linux_args=$(PATH="$fake_wsl_bin:$PATH" WSL_DISTRO_NAME=Test "$resolved_bash" -c \
      'source "$1"; CONTEXTOS_PYTHON_PLATFORM=linux; contextos_python_args "$2"; printf "%s|" "${CONTEXTOS_PYTHON_ARGS[@]}"' \
      _ "$ROOT/scripts/python-env.sh" "$portability_tmp/arg-dir")
    [ "$linux_args" = "$portability_tmp/arg-dir|" ] \
      || fail "Linux Python arguments changed in a simulated WSL shell"
    ;;
esac

if [ "$(uname -s)" = Linux ] &&
  { [ -n "${WSL_INTEROP:-}${WSL_DISTRO_NAME:-}" ] ||
    { [ -r /proc/version ] && grep -Eiq 'microsoft|wsl' /proc/version; }; } &&
  command -v wslpath >/dev/null 2>&1; then
  windows_python=${CONTEXTOS_TEST_WINDOWS_PYTHON:-$(command -v python.exe || true)}
  if [ -n "$windows_python" ] &&
    [ "$("$windows_python" -c 'import sys; sys.stdout.write(sys.platform)' 2>/dev/null || true)" = win32 ]; then
    wsl_fixture="$portability_tmp/wsl-lifecycle"
    mkdir -p "$wsl_fixture/scripts" "$wsl_fixture/state"
    cp -R "$ROOT/contextos" "$wsl_fixture/contextos"
    cp "$ROOT/AGENTS.md" "$wsl_fixture/AGENTS.md"
    cp "$ROOT/scripts/contextos.sh" "$ROOT/scripts/python-env.sh" "$wsl_fixture/scripts/"
    : > "$wsl_fixture/state/current.md"
    unc_kernel_path=$(wslpath -w "$wsl_fixture") \
      || fail "wslpath could not convert the Linux filesystem fixture"
    [ "${unc_kernel_path:0:2}" = '\\' ] \
      || fail "Linux filesystem fixture did not map to a WSL UNC path"
    wsl_output=$(cd "$wsl_fixture" && CONTEXTOS_PYTHON="$windows_python" \
      "$resolved_bash" scripts/contextos.sh --root "$wsl_fixture" start) \
      || fail "WSL UNC lifecycle start failed with Windows Python"
    printf '%s' "$wsl_output" | "$CONTEXTOS_PYTHON_CMD" -c \
      'import json, sys; report = json.load(sys.stdin); assert report["schema_version"] >= 1 and isinstance(report["state"], dict)' \
      || fail "WSL UNC lifecycle start returned invalid JSON"
    drive_test_parent=""
    case "$ROOT" in
      /mnt/[a-zA-Z]/*) drive_test_parent="$ROOT/.context-os/portability-tests" ;;
      *) if [ -w /mnt/c ]; then drive_test_parent=/mnt/c; fi ;;
    esac
    if [ -n "$drive_test_parent" ]; then
      mkdir -p "$drive_test_parent"
      wsl_drive_tmp=$(mktemp -d "$drive_test_parent/contextos-drive.XXXXXX")
      mkdir -p "$wsl_drive_tmp/scripts" "$wsl_drive_tmp/state"
      cp -R "$ROOT/contextos" "$wsl_drive_tmp/contextos"
      cp "$ROOT/AGENTS.md" "$wsl_drive_tmp/AGENTS.md"
      cp "$ROOT/scripts/contextos.sh" "$ROOT/scripts/python-env.sh" "$wsl_drive_tmp/scripts/"
      : > "$wsl_drive_tmp/state/current.md"
      drive_kernel_path=$(wslpath -w "$wsl_drive_tmp") \
        || fail "wslpath could not convert the drive fixture"
      [[ "$drive_kernel_path" =~ ^[A-Za-z]: ]] \
        || fail "drive fixture did not map to a Windows drive path"
      drive_output=$(cd "$wsl_drive_tmp" && CONTEXTOS_PYTHON="$windows_python" \
        "$resolved_bash" scripts/contextos.sh start) \
        || fail "WSL drive lifecycle start failed"
      printf '%s' "$drive_output" | "$CONTEXTOS_PYTHON_CMD" -c \
        'import json, sys; report = json.load(sys.stdin); assert report["schema_version"] >= 1 and isinstance(report["state"], dict)' \
        || fail "WSL drive lifecycle start returned invalid JSON"
      case "$ROOT" in
        /mnt/[a-zA-Z]/*)
          checkout_output=$(cd "$ROOT" && CONTEXTOS_PYTHON="$windows_python" \
            "$resolved_bash" scripts/contextos.sh start) \
            || fail "WSL drive checkout lifecycle start failed"
          printf '%s' "$checkout_output" | "$CONTEXTOS_PYTHON_CMD" -c \
            'import json, sys; report = json.load(sys.stdin); assert report["schema_version"] >= 1 and isinstance(report["state"], dict)' \
            || fail "WSL drive checkout lifecycle start returned invalid JSON"
          ;;
      esac
    else
      echo "portability: skipping WSL drive checkout test (no writable /mnt/<drive> fixture parent)"
    fi
  else
    echo "portability: skipping WSL Windows Python test (native Windows python.exe not reachable)"
  fi
else
  echo "portability: skipping WSL Windows Python test (WSL and wslpath required)"
fi

printf '#!%s\nexit 1\n' "$resolved_bash" > "$python_fallback_bin/python3"
printf '#!%s\nexec %q "$@"\n' "$resolved_bash" "$resolved_python" > "$python_fallback_bin/python"
chmod +x "$python_fallback_bin/python3" "$python_fallback_bin/python"
fallback_python=$(
  PATH="$python_fallback_path:$resolver_tool_path" CONTEXTOS_PYTHON= "$resolved_bash" -c \
    'source "$1"; printf "%s" "$CONTEXTOS_PYTHON_CMD"' _ "$ROOT/scripts/python-env.sh"
)
[ "$fallback_python" = "python" ] || fail "Python resolver did not fall back from python3 to python"

# Bytecode never lands in the repository. It goes to a private per-user cache
# when one is safe to use; otherwise none is written.
bytecode_policy() {
  env -u PYTHONDONTWRITEBYTECODE -u PYTHONPYCACHEPREFIX "$@" "$resolved_bash" -c \
    'source "$1"; printf "%s|%s" "${PYTHONDONTWRITEBYTECODE:-}" "${PYTHONPYCACHEPREFIX:-}"' \
    _ "$ROOT/scripts/python-env.sh"
}
if [ "$actual_platform" != win32 ]; then
  cache_home="$portability_tmp/cache-home"
  mkdir -p "$cache_home"
  cache_home=$(cd -P "$cache_home" && pwd -P)
  [ "$(bytecode_policy XDG_CACHE_HOME="$cache_home")" = "|$cache_home/context-os/pycache" ] \
    || fail "Python resolver does not cache bytecode outside the repository"
  env -u PYTHONDONTWRITEBYTECODE -u PYTHONPYCACHEPREFIX XDG_CACHE_HOME="$cache_home" \
    "$resolved_bash" "$ROOT/scripts/contextos.sh" --help >/dev/null
  [ -n "$(find "$cache_home/context-os/pycache" -name 'kernel.*.pyc')" ] \
    || fail "the kernel's bytecode was not cached"
  chmod 777 "$cache_home/context-os/pycache"
  [ "$(bytecode_policy XDG_CACHE_HOME="$cache_home")" = "1|" ] \
    || fail "Python resolver trusted a bytecode cache that others can write to"
  [ "$(bytecode_policy XDG_CACHE_HOME="$(cd -P "$ROOT" && pwd -P)/.git/no-such-cache")" = "1|" ] \
    || fail "Python resolver cached bytecode inside the repository"
  [ ! -e "$ROOT/.git/no-such-cache" ] \
    || fail "Python resolver created a cache directory inside the repository"
fi
[ "$(bytecode_policy XDG_CACHE_HOME= HOME=)" = "1|" ] \
  || fail "Python resolver writes bytecode without a cache directory"
[ "$(bytecode_policy PYTHONDONTWRITEBYTECODE=1)" = "1|" ] \
  || fail "Python resolver overrode PYTHONDONTWRITEBYTECODE"
encoding_policy=$(
  "$resolved_bash" -c 'source "$1"; printf "%s" "$PYTHONIOENCODING"' _ "$ROOT/scripts/python-env.sh"
)
[ "$encoding_policy" = "utf-8" ] || fail "Python resolver does not force UTF-8 subprocess output"

# An explicit CONTEXTOS_PYTHON is an instruction, not a hint. A working override
# must win, and a broken one must fail loudly instead of silently resolving to a
# different interpreter than the one that was asked for.
override_python=$(
  CONTEXTOS_PYTHON="$resolved_python" "$resolved_bash" -c \
    'source "$1"; printf "%s" "$CONTEXTOS_PYTHON_CMD"' _ "$ROOT/scripts/python-env.sh"
)
[ "$override_python" = "$resolved_python" ] || fail "CONTEXTOS_PYTHON override was not honored"

if CONTEXTOS_PYTHON="$portability_tmp/no-such-python" "$resolved_bash" -c \
  'source "$1"' _ "$ROOT/scripts/python-env.sh" >/dev/null 2>&1; then
  fail "unresolvable CONTEXTOS_PYTHON silently fell back to another interpreter"
fi

# The kernel uses Path.write_text(newline=...), so Python older than 3.10 must be
# rejected rather than accepted and left to fail later.
grep -Fq 'sys.version_info >= (3, 10)' scripts/python-env.sh \
  || fail "POSIX resolver does not enforce the Python 3.10 floor"
grep -Fq 'sys.version_info >= (3, 10)' scripts/context-os-hook.ps1 \
  || fail "PowerShell resolver does not enforce the Python 3.10 floor"
old_python_bin="$portability_tmp/old-python-bin"
mkdir -p "$old_python_bin"
printf '#!%s\nif [ "$1" = "-c" ]; then exit 1; fi\nexit 1\n' "$resolved_bash" > "$old_python_bin/python3"
printf '#!%s\nexit 1\n' "$resolved_bash" > "$old_python_bin/python"
chmod +x "$old_python_bin/python3" "$old_python_bin/python"
old_python_path="$old_python_bin"
if command -v cygpath >/dev/null 2>&1; then
  old_python_path=$(cygpath -u "$old_python_bin")
fi
if PATH="$old_python_path:$resolver_tool_path" CONTEXTOS_PYTHON= "$resolved_bash" -c \
  'source "$1"' _ "$ROOT/scripts/python-env.sh" >/dev/null 2>&1; then
  fail "Python resolver accepted an interpreter that failed the version probe"
fi

# A Windows shim can return success for a version probe yet write UTF-16/NUL
# output that corrupts command substitution. Reject it and continue to python.
nul_python_bin="$portability_tmp/nul-python-bin"
mkdir -p "$nul_python_bin"
cat > "$nul_python_bin/python3" <<EOF
#!$resolved_bash
printf '\\342\\0\\234\\0\\223\\0'
EOF
chmod +x "$nul_python_bin/python3"
printf '#!%s\nexec %q "$@"\n' "$resolved_bash" "$resolved_python" > "$nul_python_bin/python"
chmod +x "$nul_python_bin/python"
nul_python_path="$nul_python_bin"
if command -v cygpath >/dev/null 2>&1; then
  nul_python_path=$(cygpath -u "$nul_python_bin")
fi
nul_fallback=$(
  PATH="$nul_python_path:$resolver_tool_path" CONTEXTOS_PYTHON= "$resolved_bash" -c \
    'source "$1"; printf "%s" "$CONTEXTOS_PYTHON_CMD"' _ "$ROOT/scripts/python-env.sh"
)
[ "$nul_fallback" = "python" ] || fail "Python resolver accepted NUL-delimited probe output"
if PATH="$nul_python_path:$resolver_tool_path" CONTEXTOS_PYTHON="$nul_python_path/python3" \
  "$resolved_bash" -c 'source "$1"' _ "$ROOT/scripts/python-env.sh" >/dev/null 2>&1; then
  fail "explicit NUL-delimited CONTEXTOS_PYTHON silently fell back to another interpreter"
fi
# A NUL inside an otherwise valid "<platform>:<check mark>" reply must also fail;
# command substitution would silently drop it.
for nul_reply in 'linux:\0\342\234\223' 'lin\0ux:\342\234\223'; do
  printf '#!%s\nprintf '"'"'%s'"'"'\n' "$resolved_bash" "$nul_reply" > "$nul_python_bin/python3"
  chmod +x "$nul_python_bin/python3"
  if PATH="$nul_python_path:$resolver_tool_path" CONTEXTOS_PYTHON="$nul_python_path/python3" \
    "$resolved_bash" -c 'source "$1"' _ "$ROOT/scripts/python-env.sh" >/dev/null 2>&1; then
    fail "Python resolver accepted an embedded NUL in the platform probe: $nul_reply"
  fi
done

# The shell's path-option list must match the CLI's type=Path options.
cli_path_options=$("$CONTEXTOS_PYTHON_CMD" - "$ROOT/contextos/cli.py" <<'PY'
import ast, sys
tree = ast.parse(open(sys.argv[1], encoding="utf-8").read())
options = set()
for node in ast.walk(tree):
    if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_argument":
        keywords = {keyword.arg: keyword.value for keyword in node.keywords}
        kind = keywords.get("type")
        if isinstance(kind, ast.Name) and kind.id == "Path":
            options.update(arg.value for arg in node.args
                           if isinstance(arg, ast.Constant) and str(arg.value).startswith("--"))
print(" ".join(sorted(options)))
PY
)
shell_path_options=$("$resolved_bash" -c 'source "$1"; printf "%s" "$CONTEXTOS_PATH_OPTIONS"' _ "$ROOT/scripts/python-env.sh" \
  | tr ' ' '\n' | sed '/^$/d' | sort | tr '\n' ' ' | sed 's/ $//')
[ "$cli_path_options" = "$shell_path_options" ] \
  || fail "CONTEXTOS_PATH_OPTIONS drifted from the CLI path options: cli=[$cli_path_options] shell=[$shell_path_options]"

# The lifecycle wrapper must run the kernel through the resolver.
"$resolved_bash" "$ROOT/scripts/contextos.sh" doctor >/dev/null \
  || fail "scripts/contextos.sh could not run the lifecycle kernel"

# User-facing documentation must use the same interpreter-neutral entry point
# that setup and lifecycle skills use. CHANGELOG preserves historical commands.
if git grep -n -F 'python3 -m contextos' -- '*.md' ':(exclude)CHANGELOG.md'; then
  fail "user-facing documentation bypasses scripts/contextos.sh"
fi

invalid_metadata="$portability_tmp/invalid-openai.yaml"
cp .agents/skills/context-start/agents/openai.yaml "$invalid_metadata"
printf 'malformed: [\n' >> "$invalid_metadata"
if "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py "$invalid_metadata" context-start >/dev/null 2>&1; then
  fail "malformed openai.yaml metadata passed validation"
fi

invalid_policy="$portability_tmp/string-policy-openai.yaml"
sed 's/allow_implicit_invocation: false/allow_implicit_invocation: "false"/' \
  .agents/skills/context-start/agents/openai.yaml > "$invalid_policy"
if "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py "$invalid_policy" context-start >/dev/null 2>&1; then
  fail "string-valued invocation policy passed validation"
fi

invalid_prompt="$portability_tmp/prefixed-skill-openai.yaml"
sed 's/\$context-start /\$context-started /' \
  .agents/skills/context-start/agents/openai.yaml > "$invalid_prompt"
if "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py "$invalid_prompt" context-start >/dev/null 2>&1; then
  fail "prefixed skill token passed metadata validation"
fi

control_prompt="$portability_tmp/control-prompt-openai.yaml"
sed 's/brief me/brief\\u000a me/' \
  .agents/skills/context-start/agents/openai.yaml > "$control_prompt"
if "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py "$control_prompt" context-start >/dev/null 2>&1; then
  fail "escaped control character passed metadata validation"
fi

normalized_start="$portability_tmp/normalized-start.md"
normalized_setup="$portability_tmp/normalized-setup.md"
normalized_dream="$portability_tmp/normalized-dream.md"
tr -d '\r' < .claude/commands/start.md > "$normalized_start"
tr -d '\r' < .claude/commands/setup.md > "$normalized_setup"
tr -d '\r' < .claude/commands/dream.md > "$normalized_dream"

body_only_command="$portability_tmp/body-only-start.md"
sed '/^disable-model-invocation: true$/d' "$normalized_start" > "$body_only_command"
printf '\ndisable-model-invocation: true\n' >> "$body_only_command"
if "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py --command "$body_only_command" start >/dev/null 2>&1; then
  fail "body-only invocation gate passed command validation"
fi

unrestricted_start="$portability_tmp/unrestricted-start.md"
sed 's/^allowed-tools:.*/allowed-tools: [Read, Bash]/' "$normalized_start" > "$unrestricted_start"
if "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py --command "$unrestricted_start" start >/dev/null 2>&1; then
  fail "unrestricted inline Bash grant passed command validation"
fi

wildcard_start="$portability_tmp/wildcard-start.md"
sed 's/^allowed-tools:.*/allowed-tools: "Read, Glob, Bash(gws drive files list:*)"/' "$normalized_start" > "$wildcard_start"
if "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py --command "$wildcard_start" start >/dev/null 2>&1; then
  fail "gws trailing-wildcard pre-approval passed command validation"
fi

for bad_scalar in false null 123; do
  typed_command="$portability_tmp/non-string-description-$bad_scalar.md"
  sed "s/^description:.*/description: $bad_scalar/" "$normalized_setup" > "$typed_command"
  if "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py --command "$typed_command" setup >/dev/null 2>&1; then
    fail "$bad_scalar command description passed scalar-type validation"
  fi
done

boolean_tools="$portability_tmp/boolean-tools-start.md"
sed 's/^allowed-tools:.*/allowed-tools: false/' "$normalized_start" > "$boolean_tools"
if "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py --command "$boolean_tools" start >/dev/null 2>&1; then
  fail "boolean allowed-tools passed scalar-type validation"
fi

duplicate_gate="$portability_tmp/duplicate-gate-dream.md"
sed '/^disable-model-invocation: true$/a disable-model-invocation: false' \
  "$normalized_dream" > "$duplicate_gate"
if "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py --command "$duplicate_gate" dream >/dev/null 2>&1; then
  fail "duplicate false invocation gate passed command validation"
fi

private_source="$portability_tmp/private-source-dream.md"
sed 's#maintainer-core/#skills-sync/#' "$normalized_dream" > "$private_source"
if "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py --command "$private_source" dream >/dev/null 2>&1; then
  fail "private repository name passed public command provenance validation"
fi

missing_source_version="$portability_tmp/missing-source-version-dream.md"
sed '/^x-source-version:/d' "$normalized_dream" > "$missing_source_version"
if "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py --command "$missing_source_version" dream >/dev/null 2>&1; then
  fail "unpaired public command provenance passed validation"
fi

missing_source="$portability_tmp/missing-source-dream.md"
sed '/^x-source:/d' "$normalized_dream" > "$missing_source"
if "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py --command "$missing_source" dream >/dev/null 2>&1; then
  fail "reverse-unpaired public command provenance passed validation"
fi

for bad_source in \
  'maintainer-core/commands/' \
  'maintainer-core/commands/../dream.md'; do
  invalid_source="$portability_tmp/invalid-source-$(printf '%s' "$bad_source" | tr '/.' '__').md"
  sed "s#^x-source:.*#x-source: \"$bad_source\"#" "$normalized_dream" > "$invalid_source"
  if "$CONTEXTOS_PYTHON_CMD" tests/validate-openai-metadata.py --command "$invalid_source" dream >/dev/null 2>&1; then
    fail "malformed logical provenance source passed validation: $bad_source"
  fi
done
while IFS= read -r provenance_file; do
  grep -Eq '^x-source: "maintainer-core/(commands|skills)/[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*(/[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*)*"$' "$provenance_file" \
    || fail "$provenance_file has an invalid public provenance source"
  grep -Eq '^x-source-version: "[0-9a-f]{7,64}"$' "$provenance_file" \
    || fail "$provenance_file has an invalid public provenance version"
done < <(git grep -l '^x-source:' -- .claude)
if git grep -n -F 'skills-sync' -- .claude docs scripts; then
  fail "current adapter or operative documentation names a private synchronization repository"
fi

help_output=$(bash scripts/setup.sh --help)
grep -Fq -- '--agents claude,codex,cursor,devin,hermes,openclaw,opencode|auto|none' <<<"$help_output" || fail "setup help does not describe multi-agent selection"
grep -Fq -- '--agent auto|RUNTIME|none' <<<"$help_output" || fail "setup help omits the singleton compatibility alias"
grep -Fq 'Setup does not launch OpenClaw' scripts/setup.sh \
  || fail "OpenClaw setup omits the private-workspace launch boundary"
openclaw_setup_case=$(sed -n '/^  openclaw)/,/^    ;;/p' scripts/setup.sh)
test -n "$openclaw_setup_case" \
  || fail "OpenClaw setup case could not be inspected for launch behavior"
if grep -Eq '(^|[[:space:]])exec[[:space:]]+openclaw([[:space:]]|$)' <<<"$openclaw_setup_case"; then
  fail "setup can launch OpenClaw before private-workspace configuration is verified"
fi
grep -Fq '/contextos <alias> setup' <<<"$openclaw_setup_case" \
  || fail "OpenClaw setup omits the plugin command surface"
if grep -Fq 'Gateway agent RPC cwd' <<<"$openclaw_setup_case" || grep -Fq '/skill setup' <<<"$openclaw_setup_case"; then
  fail "OpenClaw setup still prints the rejected pre-plugin invocation path"
fi
grep -Fq 'Setup does not launch OpenCode' scripts/setup.sh \
  || fail "OpenCode setup omits the model and permission verification boundary"
opencode_setup_case=$(sed -n '/^  opencode)/,/^    ;;/p' scripts/setup.sh)
test -n "$opencode_setup_case" \
  || fail "OpenCode setup case could not be inspected for launch behavior"
if grep -Eq '(^|[[:space:]])exec[[:space:]]+opencode([[:space:]]|$)' <<<"$opencode_setup_case"; then
  fail "setup can launch OpenCode before model and permission settings are verified"
fi
grep -Fq '/context-setup' <<<"$opencode_setup_case" \
  || fail "OpenCode setup omits the typed lifecycle command"
grep -Fq 'Do not use --auto' <<<"$opencode_setup_case" \
  || fail "OpenCode setup omits the unsafe auto-mode boundary"
grep -Fq 'Setup does not launch Cursor' scripts/setup.sh \
  || fail "Cursor setup omits the separate-surface launch boundary"
cursor_setup_case=$(sed -n '/^  cursor)/,/^    ;;/p' scripts/setup.sh)
test -n "$cursor_setup_case" \
  || fail "Cursor setup case could not be inspected for launch behavior"
if grep -Eq '(^|[[:space:]])exec[[:space:]]+(cursor|agent)([[:space:]]|$)' <<<"$cursor_setup_case"; then
  fail "setup launches an unverified Cursor surface"
fi
devin_setup_case=$(sed -n '/^  devin)/,/^    ;;/p' scripts/setup.sh)
test -n "$devin_setup_case" \
  || fail "Devin setup case could not be inspected for launch behavior"
grep -Fq 'Setup does not launch or authenticate Devin or verify any account state' <<<"$devin_setup_case" \
  || fail "Devin setup omits the launch and managed-account boundary"
grep -Fq 'Keep .devin/config.json' <<<"$devin_setup_case" \
  || fail "Devin setup omits the CLI import guard"
if grep -Eq '(^|[[:space:]])exec[[:space:]]+devin([[:space:]]|$)' <<<"$devin_setup_case"; then
  fail "setup launches Devin"
fi
if bash scripts/setup.sh --agent invalid >/dev/null 2>&1; then
  fail "setup accepted an invalid agent"
fi
setup_write_count=$(grep -Fc 'path.write_text(' scripts/setup.sh)
setup_lf_count=$(grep -Fc 'newline="\n",' scripts/setup.sh)
test "$setup_write_count" -eq "$setup_lf_count" \
  || fail "every setup Python rewrite must explicitly preserve LF line endings"

skill_validator_fixture="$portability_tmp/skill-validator-pruning"
mkdir -p "$skill_validator_fixture/scripts" \
  "$skill_validator_fixture/.context-os/skills/ignored-local" \
  "$skill_validator_fixture/node_modules/package/skills/ignored-dependency"
cp scripts/validate-skills.sh "$skill_validator_fixture/scripts/"
cp CLAUDE.md "$skill_validator_fixture/"
git -C "$skill_validator_fixture" init -q
git -C "$skill_validator_fixture" add CLAUDE.md scripts/validate-skills.sh
git -C "$skill_validator_fixture" -c user.name=Test -c user.email=test@example.invalid commit -qm baseline
(cd "$skill_validator_fixture" && bash scripts/validate-skills.sh) >/dev/null \
  || fail "skill validation inspected ignored local or dependency trees"
mkdir -p "$skill_validator_fixture/.agents/skills/missing-skill-file"
if (cd "$skill_validator_fixture" && bash scripts/validate-skills.sh) >/dev/null 2>&1; then
  fail "skill validation stopped enforcing repository skill directories"
fi

# An old context file is worth a warning, but must not block unrelated commits.
rm -r "$skill_validator_fixture/.agents/skills/missing-skill-file"
mkdir -p "$skill_validator_fixture/projects"
printf '# Old\n\n**Last Updated:** 2020-01-01\n' > "$skill_validator_fixture/projects/old.md"
if date -d 2020-01-01 +%s >/dev/null 2>&1; then
  stale_output=$(cd "$skill_validator_fixture" && bash "$ROOT/scripts/pre-commit-hook.sh" 2>&1) \
    || fail "a stale context file blocked a commit: $stale_output"
  grep -Fq 'projects/old.md' <<<"$stale_output" \
    || fail "pre-commit hook hid the stale context warning"
fi

make_setup_fixture() {
  local destination="$1"
  local source="${2:-.}"
  local fixture_path
  local product_files=()
  mkdir -p "$destination"
  while IFS= read -r -d '' fixture_path; do
    if [ -e "$source/$fixture_path" ] || [ -L "$source/$fixture_path" ]; then
      product_files+=("$fixture_path")
    fi
  done < <("$CONTEXTOS_PYTHON_CMD" - "$ROOT/components/manifest.json" <<'PY'
import json
from pathlib import Path
import sys

manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
for component in manifest["components"]:
    for entry in component["paths"]:
        if entry["policy"] in {"managed", "development"}:
            sys.stdout.buffer.write(entry["path"].encode() + b"\0")
PY
  )
  (cd "$source" && tar -cf - -- "${product_files[@]}") | tar -xf - -C "$destination"
  # Seed files are user-owned. Create deterministic fixture seeds instead of
  # importing personalized content from the invoking workspace.
  while IFS= read -r -d '' fixture_path; do
    mkdir -p "$destination/$(dirname "$fixture_path")"
    : > "$destination/$fixture_path"
  done < <("$CONTEXTOS_PYTHON_CMD" - "$ROOT/components/manifest.json" <<'PY'
import json
from pathlib import Path
import sys

manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
for component in manifest["components"]:
    for entry in component["paths"]:
        if entry["policy"] == "seed":
            sys.stdout.buffer.write(entry["path"].encode() + b"\0")
PY
  )
  printf '# [Your Name] — Context\n' > "$destination/CLAUDE.md"
  printf '# Routing\n' > "$destination/ROUTING.md"
  printf '{}\n' > "$destination/.claude/settings.json"
  # Tracked workspace configuration is caller-owned and extensible; it is not
  # part of a clean setup fixture regardless of JSON or legacy YAML format.
  # Setup's prompt sequence must remain stable after a user removes the optional
  # seed project from their own workspace. An empty fixture directory is enough
  # to exercise the removal prompt without fabricating tracked source content.
  mkdir -p "$destination/projects/example-musician"
  git -C "$destination" init -q
  git -C "$destination" config user.name "Portability Test"
  git -C "$destination" config user.email "portability@example.invalid"
  git -C "$destination" config core.autocrlf false
  git -C "$destination" add -A
  git -C "$destination" commit -qm baseline
  git -C "$destination" remote add origin https://example.invalid/context.git
}

contaminated_source="$portability_tmp/setup-source-with-user-config"
contamination_fixture="$portability_tmp/setup-fixture-without-user-config"
mkdir -p "$contaminated_source"
printf '{"agents":["openclaw"]}\n' > "$contaminated_source/contextos.workspace.json"
printf 'agents:\n  - openclaw\n' > "$contaminated_source/workspace.yaml"
mkdir -p "$contaminated_source/scripts"
printf 'tracked fixture\n' > "$contaminated_source/scripts/setup.sh"
mkdir -p "$contaminated_source/.claude"
printf '{"private":true}\n' > "$contaminated_source/.claude/settings.local.json"
printf 'secret\n' > "$contaminated_source/.env.local"
git -C "$contaminated_source" init -q
git -C "$contaminated_source" config user.name "Portability Test"
git -C "$contaminated_source" config user.email "portability@example.invalid"
git -C "$contaminated_source" add contextos.workspace.json workspace.yaml scripts/setup.sh
git -C "$contaminated_source" commit -qm baseline
make_setup_fixture "$contamination_fixture" "$contaminated_source"
test ! -e "$contamination_fixture/contextos.workspace.json" \
  || fail "setup fixture copied caller-owned contextos.workspace.json"
test ! -e "$contamination_fixture/workspace.yaml" \
  || fail "setup fixture copied caller-owned workspace.yaml"
test ! -e "$contamination_fixture/.claude/settings.local.json" \
  || fail "setup fixture copied ignored Claude settings"
test ! -e "$contamination_fixture/.env.local" \
  || fail "setup fixture copied ignored environment data"
test -f "$contamination_fixture/scripts/setup.sh" \
  || fail "setup fixture inventory dropped a declared product file"

invalid_workspace_fixture="$portability_tmp/invalid-workspace-validation"
make_setup_fixture "$invalid_workspace_fixture"
"$CONTEXTOS_PYTHON_CMD" - "$invalid_workspace_fixture/contextos.workspace.json" \
  "$ROOT/workspace/example.json" <<'PY'
from pathlib import Path
import json
import sys

config = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
config["agents"] = ["not-a-runtime"]
Path(sys.argv[1]).write_text(json.dumps(config) + "\n", encoding="utf-8", newline="\n")
PY
if (cd "$invalid_workspace_fixture" && \
  "$resolved_bash" scripts/contextos.sh workspace show) >/dev/null 2>&1; then
  fail "workspace show accepted an otherwise-valid config with an unknown runtime"
fi
grep -Fq '"$BASH" scripts/contextos.sh workspace show' scripts/validate-all.sh \
  || fail "workspace validation does not gate on the caller configuration"

# --workspace must pass on a workspace someone has actually set up: agents
# selected, state filled in, a project added and the example project removed.
used_workspace_fixture="$portability_tmp/used-workspace"
mkdir -p "$used_workspace_fixture"
while IFS= read -r -d '' tracked_path; do
  if [ -e "$tracked_path" ]; then
    printf '%s\0' "$tracked_path"
  fi
done < <(git ls-files -z) | tar --null -T - -cf - | tar -xf - -C "$used_workspace_fixture"
(
  cd "$used_workspace_fixture"
  rm -rf projects/example-musician
  mkdir -p projects/lantern .context-os
  # The product's own suites expect an untouched template and must not run here.
  printf 'echo "product suite ran" >&2\nexit 1\n' > tests/test-portability.sh
  printf '# Lantern\n\n**Last Updated:** 2020-01-01\n' > projects/lantern/context.md
  printf '# Current State\n\n**Last Updated:** 2026-01-01\n\n- Ship CSV export.\n' > state/current.md
  "$CONTEXTOS_PYTHON_CMD" - <<'PY'
from pathlib import Path
import json

config = json.loads(Path("workspace/example.json").read_text(encoding="utf-8"))
config["agents"] = ["claude", "codex"]
Path("contextos.workspace.json").write_text(
    json.dumps(config, indent=2) + "\n", encoding="utf-8", newline="\n"
)
PY
  git init -q
  git config user.name Test
  git config user.email test@example.invalid
  git add -A
  git commit -qm workspace
)
used_workspace_output=$(cd "$used_workspace_fixture" && \
  "$resolved_bash" scripts/validate-all.sh --workspace 2>&1) \
  || fail "workspace validation rejected a normally used workspace: $used_workspace_output"
mkdir -p "$used_workspace_fixture/.agents/skills/broken"
if (cd "$used_workspace_fixture" && \
  "$resolved_bash" scripts/validate-all.sh --workspace) >/dev/null 2>&1; then
  fail "workspace validation accepted a skill directory without SKILL.md"
fi

for invalid_setup_args in \
  '--agents claude,claude' \
  '--agents none,claude' \
  '--agents missing' \
  '--agent claude,codex' \
  '--agent claude --agents codex' \
  '--agents claude --agents codex'; do
  read -r -a invalid_setup_argv <<<"$invalid_setup_args"
  if bash scripts/setup.sh "${invalid_setup_argv[@]}" >/dev/null 2>&1; then
    fail "setup accepted invalid or ambiguous selection: $invalid_setup_args"
  fi
done

setup_test_path="$(dirname "$(command -v "$CONTEXTOS_PYTHON_CMD")"):$(dirname "$(command -v git)"):/usr/bin:/bin"

hostile_bash_bin="$portability_tmp/hostile-bash-bin"
hostile_bash_marker="$portability_tmp/hostile-bash-launched"
mkdir -p "$hostile_bash_bin"
printf '#!%s\nprintf launched > %q\nexit 97\n' \
  "$resolved_bash" "$hostile_bash_marker" > "$hostile_bash_bin/bash"
chmod +x "$hostile_bash_bin/bash"
hostile_bash_path="$hostile_bash_bin"
if command -v cygpath >/dev/null 2>&1; then
  hostile_bash_path=$(cygpath -u "$hostile_bash_bin")
fi

multi_agent_fixture="$portability_tmp/multi-agent-selection"
make_setup_fixture "$multi_agent_fixture"
multi_agent_output=$(printf 'y\r\n\r\nn\r\nn\r\ny\r\ny\r\nn\r\n' | (
  cd "$multi_agent_fixture" &&
  PATH="$hostile_bash_path:$setup_test_path" "$resolved_bash" scripts/setup.sh --agents codex,claude
) 2>&1)
test ! -e "$hostile_bash_marker" \
  || fail "setup re-resolved a hostile nested bash instead of reusing its current shell"
"$CONTEXTOS_PYTHON_CMD" - "$multi_agent_fixture/contextos.workspace.json" <<'PY'
from pathlib import Path
import json
import sys

config = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
assert config["agents"] == ["claude", "codex"], config["agents"]
PY
"$CONTEXTOS_PYTHON_CMD" - "$multi_agent_fixture/.context-os/hosts.json" <<'PY'
from pathlib import Path
import json
import sys

hosts = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["hosts"]
assert sorted(hosts) == ["claude", "codex"], sorted(hosts)
PY
test ! -e "$multi_agent_fixture/workspace.yaml" \
  || fail "multi-agent setup did not transactionally retire legacy YAML"
grep -Fq 'Apply this exact tracked-agent proposal?' <<<"$multi_agent_output" \
  || fail "multi-agent setup did not present an exact proposal approval gate"
grep -Fq '"runtime_identity": "self-reported"' <<<"$multi_agent_output" \
  || fail "multi-agent setup did not report its transaction receipt"
unexpected_setup_paths=$(git -C "$multi_agent_fixture" status --short | \
  grep -Ev '^( D workspace\.yaml|\?\? contextos\.workspace\.json)$' || true)
test -z "$unexpected_setup_paths" \
  || fail "multi-agent setup changed unselected adapter or unrelated paths: $unexpected_setup_paths"

# The CRLF blank-name case above must still skip personalization; a populated
# CRLF answer must keep the name while dropping only the line terminator.
name_fixture="$portability_tmp/crlf-name-selection"
make_setup_fixture "$name_fixture"
printf 'y\r\nTest Name\r\nn\r\nn\r\nn\r\ny\r\nn\r\n' | (
  cd "$name_fixture" &&
  PATH="$setup_test_path" "$resolved_bash" scripts/setup.sh --agents none
) >/dev/null 2>&1
"$CONTEXTOS_PYTHON_CMD" - "$name_fixture/CLAUDE.md" <<'PY'
from pathlib import Path
import sys

content = Path(sys.argv[1]).read_bytes()
assert b'Test Name' in content and b'[Your Name]' not in content, content
assert b'\r' not in content, content
PY

devin_fixture="$portability_tmp/devin-cli-selection"
make_setup_fixture "$devin_fixture"
devin_output=$(printf 'y\n\nn\nn\nn\ny\nn\n' | (
  cd "$devin_fixture" &&
  PATH="$setup_test_path" bash scripts/setup.sh --agents devin
) 2>&1)
"$CONTEXTOS_PYTHON_CMD" - "$devin_fixture/contextos.workspace.json" <<'PY'
from pathlib import Path
import json
import sys

config = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
assert config["agents"] == ["devin"], config["agents"]
hosts_path = Path(sys.argv[1]).parent / ".context-os" / "hosts.json"
assert "devin" in json.loads(hosts_path.read_text(encoding="utf-8"))["hosts"]
PY
grep -Fq 'Registered selected runtimes on this host: devin' <<<"$devin_output" \
  || fail "Devin CLI setup did not register the local runtime"
grep -Fq 'remote onboarding remains unverified' <<<"$devin_output" \
  && fail "Devin CLI setup reported a managed-account runtime"

# Subset and none reruns are no-ops; a disjoint selection expands the set.
subset_output=$(printf 'y\n\nn\nn\nn\n' | (
  cd "$multi_agent_fixture" &&
  PATH="$setup_test_path" bash scripts/setup.sh --agents claude
))
grep -Fq 'already contains this selection' <<<"$subset_output" \
  || fail "subset setup rerun did not preserve the configured set"
printf 'y\n\nn\nn\nn\ny\nn\n' | (
  cd "$multi_agent_fixture" &&
  PATH="$setup_test_path" bash scripts/setup.sh --agents hermes,openclaw
) >/dev/null
"$CONTEXTOS_PYTHON_CMD" - "$multi_agent_fixture/contextos.workspace.json" <<'PY'
from pathlib import Path
import json
import sys

config = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
assert config["agents"] == ["claude", "codex", "hermes", "openclaw"], config["agents"]
PY
none_output=$(printf 'y\n\nn\nn\nn\n' | (
  cd "$multi_agent_fixture" &&
  PATH="$setup_test_path" bash scripts/setup.sh --agents none
))
grep -Fq 'already contains this selection' <<<"$none_output" \
  || fail "none setup rerun shrank or rewrote a non-empty configured set"

non_tty_fixture="$portability_tmp/non-tty-auto"
make_setup_fixture "$non_tty_fixture"
fake_agent_bin="$non_tty_fixture/fake-agent-bin"
fake_agent_marker="$non_tty_fixture/fake-agent-launched"
mkdir -p "$fake_agent_bin"
printf '#!%s\nprintf launched > %q\n' "$resolved_bash" "$fake_agent_marker" > "$fake_agent_bin/claude"
chmod +x "$fake_agent_bin/claude"
fake_agent_path="$fake_agent_bin"
if command -v cygpath >/dev/null 2>&1; then
  fake_agent_path=$(cygpath -u "$fake_agent_bin")
fi
printf 'y\n\nn\nn\nn\n' | (
  cd "$non_tty_fixture" && PATH="$fake_agent_path:$setup_test_path" bash scripts/setup.sh --agents auto
) >/dev/null
test ! -e "$non_tty_fixture/contextos.workspace.json" \
  || fail "non-TTY auto selection inferred tracked agent intent"
test ! -e "$fake_agent_marker" \
  || fail "non-TTY setup launched an installed runtime"
"$CONTEXTOS_PYTHON_CMD" - "$non_tty_fixture/.context-os/hosts.json" <<'PY'
from pathlib import Path
import json
import sys

hosts = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["hosts"]
assert sorted(hosts) == ["claude"], sorted(hosts)
PY

omitted_non_tty_fixture="$portability_tmp/non-tty-omitted"
make_setup_fixture "$omitted_non_tty_fixture"
printf 'y\n\nn\nn\nn\n' | (
  cd "$omitted_non_tty_fixture" && PATH="$setup_test_path" bash scripts/setup.sh
) >/dev/null
test ! -e "$omitted_non_tty_fixture/contextos.workspace.json" \
  || fail "non-TTY omitted selection inferred tracked agent intent"

if command -v script >/dev/null 2>&1; then
  tty_fixture="$portability_tmp/tty-selection"
  make_setup_fixture "$tty_fixture"
  tty_output=$(printf 'y\nclaude,codex\n\nn\nn\nn\ny\nn\n' | (
    cd "$tty_fixture" &&
    script -q -c "env PATH='$setup_test_path' bash scripts/setup.sh" /dev/null
  ))
  grep -Fq 'Repository agents (comma-separated' <<<"$tty_output" \
    || fail "TTY setup did not prompt for repository agents"
  "$CONTEXTOS_PYTHON_CMD" - "$tty_fixture/contextos.workspace.json" <<'PY'
from pathlib import Path
import json
import sys

config = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
assert config["agents"] == ["claude", "codex"], config["agents"]
PY
fi

# Both inline Python rewrites must preserve an LF checkout on Windows. Without
# newline="\n", TextIO converts every line to CRLF and turns the reviewed setup
# diff into a whole-file rewrite under core.autocrlf=false.
line_endings_fixture="$portability_tmp/lf-preservation"
make_setup_fixture "$line_endings_fixture"
"$CONTEXTOS_PYTHON_CMD" - "$line_endings_fixture/CLAUDE.md" "$line_endings_fixture/ROUTING.md" <<'PY'
from pathlib import Path
import sys

for raw_path in sys.argv[1:]:
    path = Path(raw_path)
    path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
PY
git -C "$line_endings_fixture" add CLAUDE.md ROUTING.md
git -C "$line_endings_fixture" commit --amend --no-edit -q
printf 'y\nAda\ny\nn\nn\nn\n' | (cd "$line_endings_fixture" && bash scripts/setup.sh --agent none) >/dev/null
test "$(git -C "$line_endings_fixture" diff --numstat -- CLAUDE.md)" = $'1\t1\tCLAUDE.md' \
  || fail "setup name replacement rewrote more than one CLAUDE.md line"
git -C "$line_endings_fixture" diff --quiet -- ROUTING.md \
  || fail "setup sample-route cleanup rewrote ROUTING.md despite no matching route"
if LC_ALL=C grep -q $'\r' "$line_endings_fixture/CLAUDE.md" "$line_endings_fixture/ROUTING.md"; then
  fail "setup rewrites converted an LF checkout to CRLF"
fi

setup_fixture="$portability_tmp/repo with spaces"
make_setup_fixture "$setup_fixture"
printf 'unrelated\n' > "$setup_fixture/unrelated-user-work.txt"
special_name='Ada & Bob/Team\Ops|One'
setup_output=$(printf '%s\n' y "$special_name" n n n n | (cd "$setup_fixture" && bash scripts/setup.sh --agent none))

grep -Fqx "# $special_name — Context" "$setup_fixture/CLAUDE.md" || fail "setup did not preserve a literal special-character name"
test "$(git -C "$setup_fixture" rev-list --count HEAD)" -eq 1 || fail "setup committed despite the default-no commit prompt"
setup_git_dir=$(git -C "$setup_fixture" rev-parse --absolute-git-dir)
test ! -e "$setup_git_dir/hooks/pre-commit" || fail "setup installed a hook without approval"
git -C "$setup_fixture" diff --summary | grep -Fq 'mode change' && fail "setup changed tracked script modes"
git -C "$setup_fixture" status --short | grep -Fq '?? unrelated-user-work.txt' || fail "setup altered unrelated user work"
# setup.sh prints REPO_ROOT from bash pwd, which on MSYS is the POSIX form
# (/c/...) even when the fixture path is native (C:/...). Quote the same
# form the script will print so the expectation matches on every host.
fixture_pwd=$(cd "$setup_fixture" && pwd)
printf -v quoted_fixture '%q' "$fixture_pwd"
grep -Fq "cd $quoted_fixture && codex" <<<"$setup_output" || fail "setup did not shell-quote a spaced launch path"

before_second_run=$(git -C "$setup_fixture" status --porcelain=v1 && git -C "$setup_fixture" diff --binary)
printf 'y\nCarol\nn\nn\nn\n' | (cd "$setup_fixture" && bash scripts/setup.sh --agent none) >/dev/null
after_second_run=$(git -C "$setup_fixture" status --porcelain=v1 && git -C "$setup_fixture" diff --binary)
test "$before_second_run" = "$after_second_run" || fail "a second setup run changed the reviewed write set"
grep -Fqx "# $special_name — Context" "$setup_fixture/CLAUDE.md" || fail "a second name corrupted an already initialized header"

commit_fixture="$portability_tmp/commit-scope"
make_setup_fixture "$commit_fixture"
printf 'unrelated\n' > "$commit_fixture/unrelated-user-work.txt"
printf 'y\nAda & Bob\nn\nn\nn\nn\ny\n' | (cd "$commit_fixture" && bash scripts/setup.sh --agent none) >/dev/null
test "$(git -C "$commit_fixture" rev-list --count HEAD)" -eq 2 || fail "approved setup commit was not created"
test "$(git -C "$commit_fixture" show --pretty= --name-only HEAD)" = "CLAUDE.md" || fail "setup commit included a path outside its reviewed write set"
git -C "$commit_fixture" status --short | grep -Fq '?? unrelated-user-work.txt' || fail "setup commit captured unrelated user work"

# The documented first run: select agents, then accept the offered commit.
agents_commit_fixture="$portability_tmp/agents-commit"
make_setup_fixture "$agents_commit_fixture"
printf 'y\nAda\nn\nn\nn\ny\ny\n' | \
  (cd "$agents_commit_fixture" && bash scripts/setup.sh --agents claude,codex) >/dev/null \
  || fail "setup failed after the agent selection and commit were approved"
test "$(git -C "$agents_commit_fixture" show --pretty= --name-only HEAD | tr '\n' ' ')" = "CLAUDE.md contextos.workspace.json " \
  || fail "setup commit did not contain exactly the name and agent selection"

# A verified release is extracted and then git-initialized, so nothing is tracked.
untracked_fixture="$portability_tmp/untracked-release"
make_setup_fixture "$untracked_fixture"
rm -rf "$untracked_fixture/.git"
git -C "$untracked_fixture" init -q
git -C "$untracked_fixture" config user.name Test
git -C "$untracked_fixture" config user.email test@example.invalid
printf 'y\nAda\ny\nn\nn\ny\ny\n' | \
  (cd "$untracked_fixture" && bash scripts/setup.sh --agents claude) >/dev/null \
  || fail "setup failed in a fresh release after the example project was removed"
test "$(git -C "$untracked_fixture" rev-list --count HEAD)" -eq 1 \
  || fail "setup did not create the approved commit in a fresh release"

no_git_fixture="$portability_tmp/no-git"
make_setup_fixture "$no_git_fixture"
rm -rf "$no_git_fixture/.git"
no_git_output=$(printf 'y\nAda\nn\nn\ny\n' | \
  (cd "$no_git_fixture" && GIT_CEILING_DIRECTORIES="$portability_tmp" bash scripts/setup.sh --agents claude)) \
  || fail "setup failed outside a git checkout"
grep -Fq 'Setup complete' <<<"$no_git_output" || fail "setup without git never reached its next steps"

privacy_fixture="$portability_tmp/public-existing-remote"
make_setup_fixture "$privacy_fixture"
git -C "$privacy_fixture" remote set-url origin https://github.com/example/public-context.git
privacy_output=$(printf 'n\n' | (cd "$privacy_fixture" && bash scripts/setup.sh --agent none))
grep -Fq 'Keep it local-only or use a private remote by default' <<<"$privacy_output" || fail "existing-remote setup omitted privacy preflight"
grep -Fq 'stopped before collecting or writing personal context' <<<"$privacy_output" || fail "default-no setup did not stop before personalization"
git -C "$privacy_fixture" diff --quiet || fail "default-no privacy path wrote tracked content"
test "$(git -C "$privacy_fixture" rev-list --count HEAD)" -eq 1 || fail "default-no privacy path created a commit"

no_remote_fixture="$portability_tmp/no-remote"
make_setup_fixture "$no_remote_fixture"
git -C "$no_remote_fixture" remote remove origin
no_remote_output=$(printf 'n\n' | (cd "$no_remote_fixture" && bash scripts/setup.sh --agent none))
grep -Fq 'visibility and intended audience' <<<"$no_remote_output" || fail "no-remote setup omitted unconditional audience warning"
git -C "$no_remote_fixture" diff --quiet || fail "no-remote default-no path wrote tracked content"

memory_notice_fixture="$portability_tmp/claude-memory-notice"
make_setup_fixture "$memory_notice_fixture"
memory_notice_output=$(printf 'y\n\nn\nn\nn\ny\nn\n' | (cd "$memory_notice_fixture" && PATH="$(dirname "$(command -v "$CONTEXTOS_PYTHON_CMD")"):$(dirname "$(command -v git)"):/usr/bin:/bin" bash scripts/setup.sh --agent claude))
grep -Fq 'auto-memory is enabled by default' <<<"$memory_notice_output" || fail "local Claude onboarding omitted auto-memory default"
grep -Fq 'Inspect it with /memory' <<<"$memory_notice_output" || fail "local Claude onboarding omitted /memory inspection"
grep -Fq 'autoMemoryEnabled: false' <<<"$memory_notice_output" || fail "local Claude onboarding omitted opt-out setting"

template_fixture="$portability_tmp/template-remote"
make_setup_fixture "$template_fixture"
git -C "$template_fixture" remote set-url origin https://github.com/conorbronsdon/agent-context-os.git
template_output=$(printf 'y\n\n\n\nn\nn\nn\n' | (cd "$template_fixture" && bash scripts/setup.sh --agent none))
grep -Fq 'Your git remote still points to the template repo' <<<"$template_output" || fail "template remote replacement path was not offered"
warning_line=$(grep -n 'This workspace can contain identity' scripts/setup.sh | cut -d: -f1)
name_line=$(grep -n 'Name to place in CLAUDE.md' scripts/setup.sh | cut -d: -f1)
test -n "$warning_line" && test -n "$name_line" && test "$warning_line" -lt "$name_line" || fail "privacy warning did not precede personalization"

for skill in context-setup context-update context-end; do
  grep -Fq 'scripts/contextos.sh propose' ".agents/skills/$skill/SKILL.md" || fail "$skill does not route mutation through the kernel"
  if grep -Fq 'python3 -m contextos' ".agents/skills/$skill/SKILL.md"; then
    fail "$skill hardcodes python3 instead of the resolved interpreter wrapper"
  fi
  grep -Fq 'scripts/contextos.sh apply' ".agents/skills/$skill/SKILL.md" || fail "$skill does not route approval through the kernel"
done

test -f .codex/hooks.json || fail "missing Codex hook adapter"
test -f adapters/hermes/hooks.example.yaml || fail "missing Hermes hook adapter"
test -f contextos/__main__.py || fail "missing deterministic lifecycle kernel"
"$CONTEXTOS_PYTHON_CMD" -m unittest discover -s tests -p 'test_contextos_kernel.py' >/dev/null \
  || fail "kernel conformance failed"
"$CONTEXTOS_PYTHON_CMD" -m unittest discover -s tests -p 'test_runtime_manifests.py' >/dev/null \
  || fail "kernel or runtime manifest conformance failed"

echo "Portability checks passed"
