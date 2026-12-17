# Nightscout qualification handoff

A fresh worker can start here without the planning conversation. The aim is a reviewable upstream contribution that supports legacy reads and v3, preserves measurement meaning and meets HA quality expectations. Home automations and treatment decisions are outside this integration.

## Start now

[Check the plan, evidence files and independent handbacks](EVIDENCE.md) before accepting a worker report or starting a dependent assignment.

**New coordinator or switching providers?** Read the [runner and orchestration guide](ENVIRONMENT.md) first. It covers independent handbacks, setup, runner isolation and E1–E5 acceptance limits.

Give each independent worker one of **Q01, Q02, Q03, Q04**. A single worker can follow the same queue in order. Copy this instruction and replace Q01 with the selected ID.

> Read docs/qualification/WORKER.md, SIGNALS.md and Q01.md from this documentation revision. Keep that revision separate from the product under test. Audit only Q01 at 27e251a1761b8e919d0adababf63ab2307ef21c7 using synthetic inputs. Complete every numbered case and the negative control or record the exact blocker. Return a populated receipt.json and the requested evidence. No production edits, publication, merges or owner approvals. A substantiated failure is a successful investigation.

| Task | Priority | Reviewed inputs | Assignment |
|---|---|---|---|
| [Q01](Q01.md) | P0 | Ready | Reconcile the contribution stack |
| [Q02](Q02.md) | P0 | Ready | Audit the tests independently |
| [Q03](Q03.md) | P0 | Ready | Prove temporal correctness |
| [Q04](Q04.md) | P0 | Ready | Prove numerical fidelity |
| [Q05](Q05.md) | P0 | Q01 | Verify API selection and renewal |
| [Q06](Q06.md) | P0 | Q01, Q03 | Prove failure containment |
| [Q07](Q07.md) | P0 | Q03, Q04 | Verify age, reservoir and forecast sources |
| [Q08](Q08.md) | P1 | Q03, Q06 | Audit cache integrity and backfill |
| [Q09](Q09.md) | P1 | Q01, Q06 | Validate installed HA support |
| [Q10](Q10.md) | P1 | Q01, Q05 | Verify treatment quantities and intervals |
| [Q11](Q11.md) | P1 | Q01 | Review privacy boundaries |
| [Q12](Q12.md) | P1 | Q02 | Verify release gates and evidence |
| [Q13](Q13.md) | P1 | Q03, Q04 | Check rendered card behaviour |
| [Q14](Q14.md) | P2 | Q06, Q08, Q10 | Establish resource bounds and durability |
| [Q15](Q15.md) | P2 | Q01, Q02, Q09, Q11, Q12 | Reassess HA quality evidence |

The [queue](plan.json) names paths, case IDs, deliverables and prerequisites. A prerequisite is satisfied by a reviewed report including confirmed failures where the downstream inputs are available. Block only the dependent cases when evidence is missing. The queue is portable JSON for a scheduler or human. It has no deployment authority or dependency on a private runner. [Worker and reviewer protocol](WORKER.md) · [Signal map](SIGNALS.md) · [PR snapshot](branches.json) · [Remediation and promotion](PROMOTION.md).

## Why start here

1. Establish which code is under review. [PR #15](https://github.com/Jackson-Devices/ha-nightscout-extended/pull/15) targets stage/dec04-12-native-device-proof. Its candidate was [29 commits ahead of fork main](https://github.com/Jackson-Devices/ha-nightscout-extended/compare/f0e1f7bda4abdb8e333de0375c97d5e7ce49af5f...27e251a1761b8e919d0adababf63ab2307ef21c7) at capture on 13 December 2026. PR status alone cannot resolve the earlier contribution branches.
2. Establish whether evidence would detect a mistake. The [candidate Validate run](https://github.com/Jackson-Devices/ha-nightscout-extended/actions/runs/47526318159) and [PR policy run](https://github.com/Jackson-Devices/ha-nightscout-extended/actions/runs/47526357068) succeeded. The previous batch reported 269 API, 234 installed HA and 37 card tests with 99.25% combined coverage. Those are historical observations. Recount before crediting a new head.
3. Challenge time and precision first. A repeated value with a newer measurement and an old value fetched successfully are opposite cases. HA and stock can display different rounded numbers from the same correct source. A naïve assertion can miss both faults.
4. Follow the source through every layer. A missing forecast can originate in the uploader, stock plugin, permissions, selection, freshness, state publication or rendering. Prove the first point of divergence before proposing a fix.

## Unresolved at capture

The [quality inventory](../quality/ha-rules.json) has 54 entries. Five automated and three measured entries still need appropriate run evidence. Of 43 manual entries, four are proposed exceptions. Two explicitly open items concern branding and safe relocation. Only docs-conditions is recorded exempt. The [existing review packet](../quality/rule-review.md) is the starting evidence. The next owner question concerns discovery, separately from address updates. Do not assume approval.

The declared minimum HA release had import evidence. The installed baseline used 2026.10.4. The sensor PRs raised warning-reason proof separately from unavailability. Recheck both on the cumulative tree. These are evidence questions, not declarations of defects. All Q tasks start unexecuted.
