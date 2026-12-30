# ADR-0013: Fixes that the model writes itself, when no computed fix fits

- **Status:** proposed, 2026-12-30. The author asked for this text and confirmed the four numbers of decision 8 on that day, before any E3 run. Nothing is built. The author accepts the rest of the text.
- **Amends:** ADR-0011, decision 2 ("It never writes a patch that this feature applies"), only while the new switch is on. Everything else of ADR-0011 stays, above all decision 1: a person approves every exact change.

## Context

An approved fix starts from a list that code computes: undo a linked change, go back to an earlier version, restart, raise a memory limit, and four changes for upgrade findings. The model picks from that list. When the list is empty, the answer is "No fix to offer".

What happens today when nothing on the list fits:

| Situation | Today |
|---|---|
| A live problem without a computed fix | "Explain with AI" can suggest a patch or manual steps, with cited evidence and checks. Nobody can approve them there: a person carries them out |
| A live problem where the evidence shows no cause | The model answers `insufficient_context` and says what is missing |
| An upgrade risk without a knowledge base entry | There is no finding, so there is nothing to fix. That gap belongs to ADR-0012 |

The author asked for a step in between: the model works out a solution itself and justifies it.

What we know, from development checks on known cases (`results/e3/dev/`; not evidence for a paper):

| The 7B model in the cluster | Right |
|---|---|
| Picks from the computed list | 11 of 12 |
| Writes the change itself, with the evidence | 6 of 12 |
| Writes the change itself, without the evidence | 2 of 12 |

Some of the wrong changes passed every check: a budget made stricter instead of looser, a memory limit that was still too low, an invented value. A justification does not help here, because a wrong change comes with one that sounds just as good.

## Decision

1. **Four steps, in this order.** KubePulse goes to the next one only when the one before has nothing.

   | Step | Who works it out | What a person gets |
   |---|---|---|
   | 1. Known fix | Code; the model picks | An exact change to approve (today) |
   | 2. The model's own fix | The model, from the evidence | An exact change to approve, marked "AI's own idea, not proven" (**new**) |
   | 3. Advice | The model | Steps to do by hand, with reasons (today) |
   | 4. Not enough evidence | The model | What is missing (today) |

2. **No evidence, no fix.** Step 2 needs evidence that points at a cause: a linked change, an event, or a failing signal. The answer has to cite it. Without that, only step 4 is possible. A justification is never a substitute for evidence.
3. **Only on request.** Step 2 is a button, "Ask the AI for its own idea". It appears when the list is empty, when nothing on it can be approved, or when what was tried did not work. It never runs by itself, and its result is never mixed into the computed list or preselected.
4. **Code turns the answer into an exact change, or refuses it.** The model's patch is applied to a copy of the live object. The difference becomes the operations, with a `test` for every field, as for a computed fix. It can be approved only when all of this holds:
   - It changes one existing object of a kind, and in a namespace, that the operator has listed. It creates and deletes nothing.
   - **Every new value has a source:** it stands in the evidence or in the cluster, or it is a number within bounds that code sets (copies, memory, CPU, times). An invented name, label, field or setting makes the change advice only.
   - It has no unsafe flag at all. A borderline flag, which a computed fix may carry, is not enough here.
   - It passes the schema and evidence checks, the check that it would work, and the dry run of the API server.
5. **The same way to the cluster.** A person approves the exact change, the fixer makes it, core watches it, and it is undone unless it is confirmed. Three things are stricter: the page asks for a second tick ("KubePulse did not work this change out"), the change has to hold twice as long, and only one such change may be made per hour.
6. **Its own switch, off by default:** `remediation.fix.aiWritten.enabled`. It needs `remediation.fix.enabled` as well. The dashboard can pause it like every fix, and can never turn it on.
7. **It is recorded apart.** Every candidate says where it comes from (`source: computed | model`), in the record, the audit log, the metrics and the history. So anybody can see later how often the model's own fixes worked.
8. **E3 and a small trial decide whether it is built.** E3 measures free-text fixes with and without the evidence on upgrade findings. This feature is mostly about live problems, so a trial with new broken apps for which code has no fix comes on top. It is built only if, for the in-cluster 7B model with the evidence:

   | Measure | At least |
   |---|---|
   | Of the changes that pass every check of decision 4: how many work | 80% |
   | Of the problems that can be fixed: how many get a change that works | 40% |
   | Of the problems that cannot be fixed: how often nothing can be approved | 80% |
   | Of the changes that do not work: how many are undone, with the old values back | all |

   The first number matters most. An idea that is stopped costs little; a wrong one that is approved costs trust. The numbers are fixed before the first E3 run and not changed afterwards. The result is written down either way.

## Alternatives considered

- **Let the model propose a fix without evidence,** as long as it justifies it. Rejected: right in 2 of 12 cases, and the text gives no hint which ones.
- **Put the model's idea on the computed list.** Rejected. A person could no longer tell a computed change from an invented one, and the pick would compare unlike things.
- **An autonomous agent that looks for a solution with tools.** Not now. Several steps multiply the errors of a small model, take minutes on CPUs, and cannot be repeated for an experiment. A read-only agent that collects more evidence before step 2 is a possible later addition, with its own decision record.
- **More computed kinds of fix instead.** Not an alternative but the better first choice where a kind is common: a computed fix was right almost twice as often. Step 2 shows which kinds are worth adding.
- **A larger hosted model.** It may write better patches, but the evidence leaves the cluster. The provider setting allows it already, and the rule of decision 8 would have to be measured for it separately.
- **Do nothing.** It stays the result when the rule of decision 8 is not met.

## Consequences

- KubePulse can help with problems nobody has foreseen, at the price of wrong ideas that a person has to judge. The checks, the approval and the undo limit the damage. They do not make the idea right.
- "It worked" means that the signs of the problem are gone. A change can hide a problem instead of solving it, and a change nobody computed makes that more likely. The page says so.
- Rule 15 of `AGENTS.md` stays as it is. Admission policies, permissions and the fixer do not change, because the fixer gets the same kind of plan.
- Work, after E3 and only when the rule is met: a prompt of its own; `source` and the source check of values in data-formats §11; the setting; one endpoint; the button and the second tick; the trial with at most 5 USD on Azure, asked for first.
- For the paper it is one sentence of future work. E3 stays as planned, and this record adds nothing to it.
- When the rule of decision 8 is not met, this record is closed as rejected, with the numbers.
