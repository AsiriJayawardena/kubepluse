# shellcheck shell=bash
# S8 helpers, sourced by the S8 scripts after scenario.env. Pure: no cluster access.

# s8_render VERSION READY_PORT OUT: render the Deployment for one application version.
s8_render() {
  case "$2" in '' | *[!0-9]*) die "s8_render: bad port '$2'" ;; esac
  sed -e "s/@VERSION@/$1/g" -e "s/@READY_PORT@/$2/g" "$SCENARIO_DIR/manifests/s8-deployment.yaml.tmpl" >"$3"
  if grep -q '@[A-Z_]*@' "$3"; then die "s8_render: unrendered placeholder in $3"; fi
}
