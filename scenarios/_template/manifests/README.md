# manifests/

YAML that `setup.sh` applies with `kc apply -f "$(kp_native_path "$SCENARIO_DIR/manifests")/<file>.yaml"`.

- Pin every image by digest and keep `PROBE_IMAGE` in `scenario.env` in step with it.
- Give probe pods tiny requests and the tolerations they need to run on every node the scenario measures.
- Put Calico `projectcalico.org/v3` objects in separate files and apply them with `calicoctl_k apply -f`.
