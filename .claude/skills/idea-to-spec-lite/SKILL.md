---
name: idea-to-spec-lite
description: Lite idea-to-spec workflow skill projected from AI SDLC Foundation. Requires core-run and never executes the workflow without it.
---

# idea-to-spec-lite

This is a lite, sequential projection of the locked AIBB `idea-to-spec` workflow
from `specification@aibb-marketplace`. The station contracts come from the real workflow YAML; the
workflow steps are represented in `workflow.yml`.

## Requirements

`core-run` and `core-report` are required. Do not execute this workflow without
the core workflow executor.

1. Check that both core skills are available.
2. If either is missing, stop before reading `workflow.yml`.
3. Report `Blocked: core executor is unavailable.`
4. Ask the user to install the core workflow executor using their APM setup.

## Run the workflow

1. Read the complete `workflow.yml`.
2. Invoke `core-run` with the complete workflow content and this skill
   directory.
3. Let `core-run` execute every step in declared order and invoke
   `core-report`.
