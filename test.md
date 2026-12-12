# Task: Establish a Centralized Engineering Design Documentation System

You are working inside the existing Personal AI (PAI) repository.

Your task is to establish a comprehensive, maintainable engineering design documentation system.

## Phase 1: Repository Audit

Before creating anything:

1. Inspect the complete repository structure.
2. Identify all major modules, submodules, packages, services and plugins.
3. Understand the existing architecture and implementation.
4. Identify existing design documents, technical specifications and architecture notes.
5. Identify duplicated, outdated or contradictory documentation.
6. Map actual source-code components to their corresponding modules.
7. Do not assume that planned features are implemented.

Do not modify application source code as part of this task.

## Phase 2: Create Documentation Structure

Create a top-level `design_docs/` directory.

Organize it hierarchically:
- Project foundation.
- Major system modules.
- Submodules.
- Individual feature designs.
- Architecture Decision Records.

Every major module must have a README.md explaining its responsibilities and linking to its feature documentation.

Features must be documented inside their appropriate module directories.

Choose module names based on the actual repository architecture, not assumptions.

## Phase 3: Create Mandatory Documentation Files

Create:

1. `design_docs/README.md`
   - Folder structure.
   - Naming conventions.
   - Document creation rules.
   - Design change management.
   - Index maintenance rules.
   - Implementation tracking.
   - Documentation quality requirements.

2. `design_docs/INDEX.md`
   - Complete hierarchical document index.
   - Links to every module and feature.
   - Document status.
   - Last updated dates.
   - ADR references.

3. `design_docs/PROJECT_STATUS.md`
   - Overall project progress.
   - Module-level implementation status.
   - Implemented features.
   - Partially implemented features.
   - Pending features.
   - Known architectural gaps.
   - Major outstanding work.

4. `design_docs/ARCHITECTURE.md`
   - Overall system architecture.
   - Major components.
   - Component responsibilities.
   - Communication patterns.
   - Execution flow.
   - Data flow.
   - External dependencies.
   - Links to detailed module designs.

5. Standard feature design document template.

6. Standard Architecture Decision Record template.

## Phase 4: Document Existing Architecture

Create documentation for the existing modules and their features.

For each module:

- Explain its purpose and responsibilities.
- Identify its submodules.
- Document its architecture.
- Describe component interactions.
- Document important interfaces and data contracts.
- Reference actual source files and classes.
- Identify dependencies.
- Describe current implementation.
- Identify incomplete functionality.
- Record known technical limitations.
- Link related tests.

Create individual feature documents for sufficiently independent features, including small but meaningful features.

Avoid creating documents for every trivial function or class.

Prioritize documenting the architecture that actually exists before documenting hypothetical future architecture.

## Phase 5: Implementation Audit

For every documented feature, compare:

A. Approved or intended design.
B. Actual source-code implementation.
C. Existing tests and verification evidence.

Classify implementation status as:

- Not Started.
- In Progress.
- Partially Implemented.
- Implemented.
- Verified.

Explicitly identify:
- Missing components.
- Design/implementation mismatches.
- Incomplete interfaces.
- Missing error handling.
- Missing tests.
- Technical debt.

Never mark something as verified without evidence.

## Phase 6: Architecture Decision Records

Create an ADR directory.

Document important existing architectural decisions where their rationale can be established from available evidence.

Do not invent historical reasoning.

Use the following template:

- Context.
- Problem.
- Decision.
- Alternatives considered.
- Consequences.
- Related modules.
- Date.
- Status.

Future architectural changes must be recorded as new ADRs when appropriate.

## Phase 7: Index and Cross-Reference Validation

Ensure:
- Every design document appears in INDEX.md.
- Every module README links to its feature documents.
- Every document has a parent module.
- All internal Markdown links resolve.
- All document IDs are unique.
- Naming conventions are consistent.
- No duplicate documents are created unnecessarily.
- No documents are orphaned.

## Phase 8: Documentation Maintenance Rules

The documentation system must enforce the following workflow for future development:

BEFORE implementation:
1. Read INDEX.md.
2. Read relevant module documentation.
3. Read related feature designs.
4. Read related ADRs.
5. Inspect the current implementation.
6. Identify whether the proposed change requires updating an existing design or creating a new one.

AFTER implementation:
1. Update the feature's implementation status.
2. Record source files changed.
3. Record tests and verification results.
4. Document deviations from the approved design.
5. Update the change history.
6. Update PROJECT_STATUS.md.
7. Update INDEX.md if necessary.
8. Create ADRs for significant architectural decisions.

## Constraints

- Do not modify application source code.
- Do not modify existing functionality.
- Preserve existing documentation.
- Do not delete historical design decisions.
- Avoid duplicate documents.
- Do not invent implementation status.
- Do not mark proposed designs as implemented.
- Keep all documentation in Markdown.
- Use relative links within the repository.
- Make the documentation understandable to a new developer.

## Final Deliverables

Provide a summary containing:

1. Final documentation directory tree.
2. List of all documents created.
3. Modules and features documented.
4. Existing implementation coverage.
5. Identified design/implementation mismatches.
6. Incomplete and unverified features.
7. Important architectural decisions documented.
8. Index and link validation results.
9. Any areas that could not be audited.

The final result should establish a sustainable engineering documentation system, not merely generate a collection of Markdown files.