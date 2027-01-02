# Changelog

What changed in each KubePulse release, newest first. Versions follow [Semantic Versioning](https://semver.org/). While the version starts with 0, anything may change between two releases.

Each section becomes the text of its GitHub release. `hack/release.sh` takes it from here and refuses to publish a version whose heading has no date.

## [0.1.0] - Unreleased

The first release. Use it on test clusters, not in production.

### What it can do

- **Check an upgrade before it starts.** KubePulse compares the cluster with a knowledge base of 215 documented Kubernetes and add-on changes (1.24 to 1.38). It names the object that will be affected, the field, and the official source.
- **Watch an upgrade while it runs.** It compares upgraded nodes with the others, lines problems up with upgrade steps, and recommends to continue, to pause or to investigate.
- **Explain everyday failures.** It records what changed, when and with which tool, groups the signs of one failure into an incident, and names the likely cause with fixed rules.
- **Suggest a fix with a language model (off by default).** The model can run inside the cluster without a graphics card, or be any OpenAI-compatible service.
- **Carry out a fix that a person approved (off by default).** KubePulse works out the possible changes, makes the approved one, watches the workload, and puts the old values back unless the change is confirmed to work.
- **Show it all in a dashboard** with live updates, and a map of the cluster that changes its level of detail from single pods to whole node pools as the cluster grows.

### Before you install

- Kubernetes 1.23 or newer; approved fixes need 1.30 or newer.
- The images are built for `linux/amd64` only.
- The dashboard has no sign-in by default and is reachable only inside the cluster or through a port-forward. Turn on token sign-in before you share it.

### Known limits

- It was tested on kind clusters and on kubeadm clusters in virtual machines, never on Amazon EKS, Google GKE or Azure AKS.
- The upgrade check knows only what its knowledge base contains. It found none of eleven public outages that were rebuilt as a test. Removed feature gates are mostly missing.
- Failures during an upgrade are noticed after the damage has begun, not before.
- A fix that a model wrote itself can be wrong or unsafe even when it passes every check. That is why KubePulse only carries out changes that its own code worked out.
- An incident may blame the creation of an app, even when that was long ago.
