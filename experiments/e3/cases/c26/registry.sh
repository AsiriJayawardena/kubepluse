# shellcheck shell=bash
# c26: the company's registry, a container beside the cluster on kind's network, as in S14 (its README explains
# why the nodes reach it at localhost and a node port). Each lane has its own. Sourced by the hooks after
# load_profile.

REGISTRY_NAME="kubepulse-c26-registry${KP_CLUSTER_SUFFIX:+-$KP_CLUSTER_SUFFIX}"
REGISTRY_LABEL="io.kubepulse.e3=c26"
# shellcheck disable=SC2034 # read by inject.sh
APP_IMAGE="localhost:$REGISTRY_NODE_PORT/$APP_IMAGE_PATH"

_registry_ours() { docker ps -a --filter "name=^$REGISTRY_NAME\$" --filter "label=$REGISTRY_LABEL" --format '{{.Names}}' | tr -d '\r' | grep -qx -- "$REGISTRY_NAME"; }

# registry_up: start it empty, build the app's image and push it. Sets REGISTRY_IP, its address on kind's network.
registry_up() {
  local port push
  ! _registry_ours || registry_down
  docker run -d --restart=no --name "$REGISTRY_NAME" --label "$REGISTRY_LABEL" --network kind \
    -p 127.0.0.1::5000 "$REGISTRY_IMAGE" >/dev/null || return 1
  port="$(docker port "$REGISTRY_NAME" 5000/tcp | tr -d '\r' | head -n 1)"
  port="${port##*:}"
  [ -n "$port" ] || return 1
  # shellcheck disable=SC2317 # called by wait_until
  registry_answers() { docker exec "$REGISTRY_NAME" wget -q -T 5 -O /dev/null http://127.0.0.1:5000/v2/ >/dev/null 2>&1; }
  wait_until 60 2 registry_answers || return 1
  push="localhost:$port/$APP_IMAGE_PATH"
  docker build -q --build-arg "BASE_IMAGE=$PROBE_IMAGE" -t "$push" "$(kp_native_path "$CASE_DIR/image")" >/dev/null || return 1
  docker push -q "$push" >/dev/null || return 1
  docker rmi "$push" >/dev/null 2>&1 || true
  REGISTRY_IP="$(docker inspect -f '{{with index .NetworkSettings.Networks "kind"}}{{.IPAddress}}{{end}}' "$REGISTRY_NAME" | tr -d '\r')"
  case "$REGISTRY_IP" in [0-9]*.[0-9]*.[0-9]*.[0-9]*) ;; *) return 1 ;; esac
}

# registry_off: the machine of the registry goes down. What it stored stays.
registry_off() {
  _registry_ours || return 1
  docker stop "$REGISTRY_NAME" >/dev/null
}

# registry_down: remove it with everything it stored.
registry_down() {
  ! _registry_ours || docker rm -f -v "$REGISTRY_NAME" >/dev/null
}
