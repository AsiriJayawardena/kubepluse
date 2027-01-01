# ADR-0014: The last log patterns before a crash, as evidence for the model

- **Status:** proposed, 2027-01-01. The author asked for it on that day ("put the first one on the roadmap … and start on this"). The work happens on the branch `log-evidence` and is merged only after the E3 runs are finished, because E3 tests the frozen code. The author accepts the text.
- **Extends:** ADR-0005 (what the model may see), ADR-0009 (evidence of an incident). ADR-0011 stays as it is.

## Context

When an application crashes, the reason is often only in its log. KubePulse sees the crash loop, the exit code, a termination message if the application writes one, and recent changes. It does not see the log.

What exists already:

| Part | State |
|---|---|
| The node agent reads container logs, masks them and turns them into patterns (Drain) | Built, off by default (`agent.logTemplates.enabled`) |
| `NodeReport.status.logTemplates` lists patterns **created** in the last 5 minutes | Built |
| The evidence pack of an incident has a place for log patterns (`L` items) | Built, always empty: core does not read the report's patterns |

The list of new patterns is the wrong one for a crash. An error that the application has logged before is not new, so it is missing. An item names the namespace and the container, not the pod. And many last lines carry no level at all.

## Decision

1. **Patterns, never lines.** What leaves the node is the masked pattern, for example `password authentication failed for user <*>`. Raw log lines stay on the node, as before.
2. **At most three patterns from before a restart.** When a container restarts, the agent reads its old log file to the end. It keeps the last three patterns of that file, with the pod, the container and the time. The last lines are often a stack trace, and the reason stands above it. So indented lines are left out, and when none of the three names an error, the newest pattern that does takes the place of the oldest. The report carries the newest restart of each container, for 30 minutes and for at most 20 containers.
3. **They travel in the `NodeReport`,** in a new list `logTemplates.beforeRestart`. Core gets no permission to read logs (`pods/log`). That permission would open every log in the cluster to the process that talks to the model.
4. **Core adds them to the evidence** of an incident, only for the pods the incident is about. They pass the redaction layer a second time, get a fixed small share of the question, and stand inside a block that marks them as data. Log text can come from the users of an application, so it is the least trusted text in the question.
5. **A switch of its own, off by default:** `remediation.grounding.logPatterns`. It needs `agent.logTemplates.enabled`. With a hosted model, the patterns leave the cluster, and the operator has to choose that.
6. **Nothing else gets wider.** Code still computes the list of fixes, and no rule reads log text to do so. A person still approves each change.

## How we find out whether it helps

E3 measures KubePulse without this. Its results say nothing about log patterns, and the paper names the missing logs as a limit.

Before the switch is recommended to anyone, a small trial on new problems whose cause shows only in the log. None of them may be an E3 case. Proposed rule, for the author to confirm before the trial:

- with the patterns, the 7B model names the true cause in at least 8 of 12 problems;
- on the known development cases, it picks the right fix as often as without the patterns;
- no masked value appears in any question.

## Order of work

| Step | What | Where |
|---|---|---|
| 1 (built on the branch, 2027-01-01) | The agent keeps and reports the last patterns before a restart | `agent/`, CRD `NodeReport`, `docs/specs/agent-protocol.md`, `docs/specs/crds.md` |
| 2 (built on the branch, 2027-01-01) | Core reads them, links them to the pods of an incident and stores them with it, because the report forgets a restart after 30 minutes. `GET /incidents/{id}` shows them (`last_logs`). No question to a model contains them yet | `core/kubepulse/incidents`, `service`, `store`, `api` |
| 3 (built on the branch, 2027-01-02) | The question to the model gets the block, and the prompt a sentence about it, in a new prompt version. Behind `remediation.grounding.logPatterns`, off by default; with it off every question is the same as before | `core/kubepulse/remediation`, `fixes`. Written by someone who has not seen the E3 cases |
| 4 (built on the branch, 2027-01-02) | The incident page shows the patterns, whether or not a model is used ("Last words before the restart") | `ui/` |
| 5 | The trial | `results/`, one Azure machine, asked for first |

## Alternatives considered

- **Send the last lines as they are.** Simpler, and a person would find them more useful. But a log line can hold a password or a customer's data, and masking on the node is the only place where nothing has left yet.
- **Core reads the log through the API server when a question is asked.** No agent needed. Refused: see decision 3.
- **Let the model ask for logs itself (function calling).** A later step at most. It needs a model that plans well, makes a run hard to repeat, and adds minutes on CPUs.
- **Use the patterns in the fixed rules,** for example to name a missing password as the cause. Useful, but it needs its own evidence on how often such a rule is wrong.

## Consequences

- A log pattern can name a cause that no fix on the list addresses. "None of these fits" with a good explanation is then the best answer, not a failure.
- Masking is not perfect. A name of a customer that looks like an ordinary word stays readable. This is why both switches are off by default.
- The report grows by at most about 15 KiB per node, and only while containers restart.
- The agent sees a restart only if it was running before the crash. Lines that the rate cap dropped are missing.
