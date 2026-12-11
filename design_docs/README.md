# Engineering Design Documentation

## Purpose

This directory contains the authoritative engineering design documentation for PAI.

It tracks:
- System architecture.
- Module and feature designs.
- Design evolution.
- Architecture decisions.
- Implementation status.
- Known limitations and future work.

## 1. Folder Organization

1. Every major module must have its own numbered directory.
2. Every major module must contain a README.md.
3. Small features must be documented inside their parent module or submodule.
4. Features with independent architecture or significant complexity should have their own directory.
5. Architecture Decision Records must be stored in `99_architecture_decisions/`.
6. Never place unrelated feature documents directly in the root directory.

## 2. Naming Conventions

Use lowercase snake_case for directories and document filenames.

Examples:
- `task_output_transfer.md`
- `dependency_resolution.md`
- `plugin_lifecycle.md`
- `remote_execution_security.md`

Module directories use a two-digit numeric prefix:
- `01_orchestration`
- `02_plugin_system`
- `03_device_management`

Architecture Decision Records use:
- `ADR-0001-short-description.md`
- `ADR-0002-short-description.md`

Never use ambiguous names such as:
- `new_design.md`
- `updated_design.md`
- `final_design_v2.md`
- `latest_implementation.md`

## 3. Document Creation Rules

Every new feature design must:
1. Identify its parent module.
2. Use the standard feature design template.
3. Include a unique document ID.
4. Explain the problem and proposed solution.
5. Document the current implementation, if one exists.
6. Include implementation tasks and acceptance criteria.
7. Identify related designs and ADRs.
8. Be registered in INDEX.md.

## 4. Index Maintenance

Whenever a document is created, moved, renamed, deprecated, or superseded:

1. Update the relevant module README.md.
2. Update the master INDEX.md.
3. Update the document's cross-references.
4. Update PROJECT_STATUS.md if overall project status changes.

Do not leave broken links or orphaned documents.

## 5. Design Change Management

Never silently overwrite an approved architectural decision.

For significant changes:
1. Identify the existing design.
2. Explain the reason for the change.
3. Document the proposed modifications.
4. Explain alternatives and trade-offs.
5. Record approval where applicable.
6. Update the original design document.
7. Add a new ADR if the change affects an important architectural decision.
8. Record the change in the document history.
9. Update the master index and project status.

For small revisions, update the existing document and its change history instead of creating unnecessary duplicate files.

## 6. Implementation Tracking

Design status and implementation status are separate.

Design status:
- Proposed
- In Review
- Approved
- Deprecated
- Superseded

Implementation status:
- Not Started
- In Progress
- Partially Implemented
- Implemented
- Verified

Never mark a feature as Implemented or Verified without inspecting the source code and relevant tests.

## 7. Source Code References

Where applicable, reference:
- Actual source file paths.
- Classes and functions.
- API endpoints.
- Data models.
- Tests.
- Related configuration.

Keep references synchronized when implementation changes.

## 8. Rules for AI Coding Agents

Before implementing a feature:
1. Read the master index.
2. Read the relevant module README.
3. Read related feature designs and ADRs.
4. Inspect the actual implementation.
5. Identify inconsistencies between design and code.

After implementing a feature:
1. Update implementation status.
2. Record files and components changed.
3. Document deviations from the approved design.
4. Update tests and verification status.
5. Update the index if documentation structure changed.

Do not create duplicate design documents for existing features.
Do not claim implementation completion based only on generated code.
Do not modify approved designs without documenting the change.

## 9. Documentation Quality

Documentation must be:
- Technically accurate.
- Consistent with the actual architecture.
- Specific rather than generic.
- Traceable to source code.
- Free from obsolete or contradictory information.

The documentation should allow a new developer to understand the system without relying on previous conversations.

## 10. Scope: `design_docs/` versus `docs/`, issues, and validation

- `design_docs/` holds every engineering document (designs, specifications, plans, decisions, data flows). `docs/` holds only user-facing and operational guides (installation, setup, deployment, configuration, contributing, testing, troubleshooting). Never add a design to `docs/` ([ADR-0005](99_architecture_decisions/ADR-0005-engineering-designs-live-in-design-docs.md)).
- A module or feature not yet read carries "Not yet audited". Empty files are never left: write the placeholder text or delete the file and its index row.
- Bugs, mismatches, missing tests and debt found during an audit go into [ISSUES.md](ISSUES.md) (one row each, stable `ISS-NNNN` id). Documentation work does not change application source; fixes are recorded as suggestions.
- Document IDs: `PAI-<MODULE>-NNN` (`ORCH`, `PLG`, `DEV`, `COM`, `MEM`, `EXE`, `OBS`, `SEC`, `API`, `LLM`, `AGT`, `BIP`, `FE`, `FND`); `-000` is the module README.
- Validation: `python3 design_docs/validate.py` checks that every relative link resolves, every document id is unique, every document is listed in INDEX.md, and no file is empty. Run it after every change.
