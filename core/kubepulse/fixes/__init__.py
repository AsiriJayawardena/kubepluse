"""Approved fixes, core's side: which changes could repair a finding or an incident, and which one to try
(data-formats §11, ADR-0011).

- `model`: the plan, its candidates, and what the operator allows.
- `actions`: one function per action. Each works out its exact change from the snapshot, the change
  records and the knowledge base.
- `plan`: `plan_finding` and `plan_incident` ask every action, check each change and put them in order.

Everything here is a pure function: no cluster client, no write, no clock. The only program that writes
to a workload is the fixer (`kubepulse.fixer`), after a person approved that exact change. The fixer
never imports this package.
"""
