#!/usr/bin/env bash
# Install outside release directories as the forced command for the CI SSH key.
set -euo pipefail
umask 077

root="$HOME/drivee-copilot"
prefix=ghcr.io/lorettef/dreivee_cool_apps
cert="$root/config/test-tls/cert.pem"
[[ -z ${SSH_ORIGINAL_COMMAND:-} && $(hostname -s) == drive-assist-prod ]]
IFS= read -r sha
IFS= read -r registry_user
IFS= read -r registry_token
[[ $sha =~ ^[0-9a-f]{40}$ && $registry_user =~ ^[a-zA-Z0-9-]+$ && -n $registry_token ]]

exec 9>"$root/deploy.lock"
flock 9

previous=$(readlink -f "$root/current")
[[ $previous == "$root/releases/"* && -f $previous/compose.production.yaml ]]
docker_root=$(docker info --format '{{.DockerRootDir}}')
for directory in "$docker_root" "$root"; do
  available=$(df -Pk -- "$directory" | awk 'NR == 2 { print $4 }')
  [[ $available =~ ^[0-9]+$ && $available -ge 5242880 ]]
done

old_image=$(docker inspect --format '{{.Config.Image}}' drivee-copilot-backend-1)
old_prefix=${old_image%-backend:*}
old_sha=${old_image##*:}
[[ $old_sha =~ ^[0-9a-f]{40}$ && $old_prefix == ghcr.io/* ]]
docker image inspect "$old_prefix-frontend:$old_sha" "$old_prefix-backend:$old_sha" >/dev/null
test -r "$cert"

export DOCKER_CONFIG
DOCKER_CONFIG=$(mktemp -d)
trap 'rm -rf -- "$DOCKER_CONFIG"' EXIT
printf '%s\n' "$registry_token" | docker login ghcr.io -u "$registry_user" --password-stdin
unset registry_token
release=$(mktemp -d "$root/releases/$sha.XXXXXX")
tar -xz -C "$release"

compose() {
  local directory=$1
  shift
  docker compose --project-name drivee-copilot --env-file "$root/config/production.env" \
    -f "$directory/compose.yaml" -f "$directory/compose.production.yaml" "$@"
}

smoke() {
  local body status
  body=$(curl -fsS --max-time 10 --cacert "$cert" \
    --resolve api.drive-assist.ru:443:127.0.0.1 https://api.drive-assist.ru/api/health/) || return
  python3 -c 'import json,sys; assert json.load(sys.stdin) == {"status":"ok"}' <<< "$body" || return
  status=$(curl -fsS --max-time 10 --cacert "$cert" \
    --resolve drive-assist.ru:443:127.0.0.1 -o /dev/null -w '%{http_code}' https://drive-assist.ru/) || return
  [[ $status == 200 ]]
}

deployed_images_match() {
  local service expected actual
  for service in frontend backend; do
    expected=$(docker image inspect --format '{{.Id}}' "$prefix-$service:$sha") || return
    actual=$(docker inspect --format '{{.Image}}' "drivee-copilot-$service-1") || return
    [[ $actual == "$expected" ]] || return 1
    printf '%s %s\n' "$service" "$actual"
  done
}

export IMAGE_PREFIX="$prefix" IMAGE_TAG="$sha"
compose "$release" config --quiet
compose "$release" pull frontend backend
if ! compose "$release" up -d --no-build --pull never --wait --wait-timeout 180 ||
   ! smoke || ! deployed_images_match; then
  echo 'Deployment verification failed. Restoring previous images.' >&2
  IMAGE_PREFIX="$old_prefix" IMAGE_TAG="$old_sha" \
    compose "$previous" up -d --no-build --pull never --wait --wait-timeout 180
  smoke
  exit 1
fi

if [[ $previous != "$release" ]]; then
  ln -sfn "$previous" "$root/previous"
fi
ln -sfn "$release" "$root/current"
printf '%s\n' "$prefix" > "$release/image-prefix"
printf 'Deployed %s from %s\n' "$sha" "$prefix"
