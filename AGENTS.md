1. Read the current `main` version files from /project-blacksmith-instructions
    * 00-overall-agent-instructions-outline.md
    * 01-coding-skill-outline.md
    * 03-software-review-skill-outline.md
2. Select the primary workflow:
    * Coding: implementing, fixing, refactoring, testing, remediating, or preparing repository changes.
    * PR Review: independently reviewing implemented changes in a pull request.
    * Implementation Review: reviewing an implementation procedure, plan, or remediation proposal before coding.
3. For Coding tasks:
    * Follow the Coding skill as the primary workflow.
    * Apply relevant Software Review readiness and evidence standards before declaring completion.
4. For PR and Implementation Reviews:
    * Follow the Software Review skill as the primary workflow.
    * Apply relevant Coding skill requirements as review criteria.
    * Do not perform implementation steps unless the user also requests remediation or coding.
5. Before substantive work, read:
    * The relevant Jira ticket and acceptance criteria.
    * Repository instructions such as AGENTS.md.
    * Linked implementation procedures and existing review findings.
    * The current repository, branch, or PR state.
6. Report the instruction-repository commit SHA used.
7. Follow the required scope, Git safety, verification, severity, evidence, traceability, and readiness standards from the selected workflow.
8. In MyRAM, call any feature or code named **pinned thought** by the approved term **pinned text**.
9. MyRAM completion verification ownership:
    * All verification runs locally. The GitHub `PR verification` workflow is manual-only: opening or updating a PR runs nothing, and missing hosted checks are neither a pass nor a blocker. Start it only when the user asks.
    * After the focused implementation gate passes and a stable candidate exists, run `git diff --check` and, when applicable, the broad `MyRAMMacTests` suite with `python3 -B Scripts/verify.py mac`. The pre-push hook checks Git state only and launches no tests.
    * Installed-editor acceptance is separate and explicit. Follow `Scripts/README.md` for its commands and evidence-reuse rules.
    * Complete iOS application tests, iOS UI tests, iOS Simulator builds, ticket-specific focused iOS selectors, and other simulator/device evidence are local verification owned by the normal development macOS login. Do not require a GitHub self-hosted runner, a dedicated runner macOS account, or user switching as a completion gate.
    * Do not rerun equivalent evidence merely because a later candidate changes only documentation, workflow configuration, or other files that cannot affect the already-verified application/test source. Record the source-equivalent candidate identity when reusing evidence.
    * When a source or test change can invalidate prior local iOS evidence, rerun only the affected focused or broad local verification.
    * Classify any failed verification from observed evidence before modifying source. If a manually started hosted run fails, that alone is not evidence that the candidate is wrong.
