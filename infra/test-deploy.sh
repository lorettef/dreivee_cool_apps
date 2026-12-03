#!/usr/bin/env bash
set -euo pipefail

source_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
export HOME="$scratch"
root="$HOME/drivee-copilot"
old=1111111111111111111111111111111111111111
new=2222222222222222222222222222222222222222
obsolete=3333333333333333333333333333333333333333
release="$root/releases/$new.test"
prefix=ghcr.io/example/drivee
mkdir -p "$release/infra" "$root/releases/$old.test" "$root/config" "$scratch/bin"
cp "$source_dir/deploy.sh" "$source_dir/write-voice-env.sh" "$release/infra/"
touch "$release/infra/smoke.py"
ln -s "$root/releases/$old.test" "$root/current"
export PATH="$scratch/bin:$PATH" log="$scratch/docker.log" old new obsolete prefix

cat > "$scratch/bin/docker" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "$log"
case "$1 $2" in
  'info --format') echo "$HOME" ;;
  'image ls') printf '%s\n' "$5:$old" "$5:$new" "$5:$obsolete" "$5:latest" ;;
  'compose '*)
    if [[ $* == *'config --images frontend backend' ]]; then
      printf '%s\n' "$prefix-frontend:$new" "$prefix-backend:$new"
    elif [[ $* == *' exec '* ]]; then
      exit "${SMOKE_EXIT:-0}"
    fi
    ;;
esac
EOF
cat > "$scratch/bin/df" <<'EOF'
#!/usr/bin/env bash
printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\n'
printf 'mock 40000000 32000000 %s %s%% /\n' "$AVAILABLE" "$USAGE"
EOF
for command in flock sleep; do
  printf '#!/usr/bin/env bash\nexit 0\n' > "$scratch/bin/$command"
done
chmod +x "$scratch/bin/"*

run_deploy() {
  printf '%s\n' 'mock-wake-secret-of-at-least-32-characters' groq fish openai model '' deepseek-flash |
    bash "$release/infra/deploy.sh" "$release" "$new" 1
}

export AVAILABLE=5242879 USAGE=95
if run_deploy > "$scratch/output" 2>&1; then
  echo 'Deploy should fail below 5 GiB.' >&2
  exit 1
fi
grep -q '::warning::' "$scratch/output"
! grep -q ' pull$' "$log" || exit 1

export AVAILABLE=5242880 USAGE=80 SMOKE_EXIT=1
if run_deploy > "$scratch/output" 2>&1; then
  echo 'Deploy should fail if smoke tests fail.' >&2
  exit 1
fi
grep -q '::warning::.*80% full' "$scratch/output"
! grep -q '^image rm' "$log" || exit 1

export USAGE=79 SMOKE_EXIT=0
run_deploy > "$scratch/output" 2>&1
! grep -q '::warning::' "$scratch/output" || exit 1
grep -Fxq "image rm $prefix-frontend:$obsolete" "$log"
grep -Fxq "image rm $prefix-backend:$obsolete" "$log"
[[ $(grep -c '^image rm' "$log") == 2 ]]
[[ $(readlink "$root/previous") == "$root/releases/$old.test" ]]

run_deploy > "$scratch/output" 2>&1
[[ $(readlink "$root/previous") == "$root/releases/$old.test" ]]
echo 'Deployment disk checks and image retention passed.'
