<!-- Moved from docs/dag_task_output_design.md on 2026-12-11 (see ADR-0005). The original text follows unchanged except for rewritten links. -->

# Typed Dataflow and Artifact Management System (proposal)

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-012 |
| Module | [01 Orchestration](../../01_orchestration/README.md) |
| Design status | Partially accepted; the decision record is section 29 of [task_references_design.md](task_references_design.md) and [ADR-0002](../../99_architecture_decisions/ADR-0002-typed-dataflow-proposal-triage.md) |
| Implementation status | Only the accepted parts are planned (see [execution_records_and_provenance](../execution_engine/execution_records_and_provenance.md), [large_value_spilling](../execution_engine/large_value_spilling.md), [foreach_fan_out](foreach_fan_out.md)); everything else was rejected. Not Started |
| Moved | 2026-12-11 from `docs/dag_task_output_design.md` |

---

# PAI — Typed Dataflow and Artifact Management System
**Technical Design Document (TDD)**

**Status:** Partially accepted. Decision record (what we took, what we rejected and why): `design_docs/01_orchestration/dag_planner/task_references_design.md`, section 29.  
**Component:** DAG Execution Engine  
**Scope:** Task-to-task data transfer, typed input/output contracts, artifact management, and cross-device data movement.

---

# 1. Executive Summary

## 1.1 Problem Statement

PAI uses a Directed Acyclic Graph (DAG) to represent complex user requests as smaller executable tasks.

A task may depend on the output of another task. For example:

1. Web Search searches for research papers.
2. Browser downloads the papers.
3. Document Processor extracts their contents.
4. LLM summarizes the extracted contents.
5. File Manager saves the final report.

Although the DAG captures task dependencies, the execution engine also needs a reliable mechanism to transfer data between tasks.

The system must answer:

- How does Task B know which output from Task A it should consume?
- How are output types validated against input types?
- How are large files transferred without copying their contents through the planner?
- How does a task access an artifact located on another device?
- What happens if a task fails after producing partial outputs?
- How can task outputs be traced back to their original sources?

## 1.2 Proposed Solution

Introduce two independent but integrated subsystems:

**Data Resolver**
- Resolves upstream task outputs into downstream task inputs.
- Validates input/output contracts.
- Supports field-level mappings, transformations, fan-out, aggregation, and conditional execution.
- Produces a fully resolved execution input.

**Artifact Manager**
- Stores and manages files and large binary outputs.
- Maintains artifact metadata and content hashes.
- Resolves storage locations.
- Handles cross-device artifact transfers.
- Controls artifact access and lifecycle.

The DAG Scheduler remains responsible for execution order. The Data Resolver and Artifact Manager handle data availability and delivery.

## 1.3 Design Principles

1. Separate control flow from data flow.
2. Keep task outputs immutable after successful publication.
3. Use explicit data references rather than implicit variable sharing.
4. Validate data contracts before executing tasks.
5. Pass small structured data directly and large data through artifact references.
6. Make execution independent of the physical device hosting the data.
7. Preserve provenance and execution history.
8. Keep the LLM planner outside the trusted data-transfer mechanism.
9. Support retries without duplicating or corrupting published outputs.
10. Make data movement observable and auditable.

---

# 2. System Architecture

## 2.1 High-Level Architecture

The proposed architecture introduces the following components:

### A. DAG Planner

Responsibilities:
- Decompose user goals into executable tasks.
- Declare task dependencies.
- Define task input and output contracts.
- Generate explicit output-to-input mappings.
- Declare transformations and aggregation requirements.

The planner must not directly transfer data or access storage.

### B. DAG Scheduler

Responsibilities:
- Maintain task execution states.
- Identify tasks whose dependencies are satisfied.
- Schedule independent tasks concurrently.
- Enforce dependency completion.
- Handle retries, timeouts, and cancellation.

### C. Data Resolver

Responsibilities:
- Read upstream task outputs.
- Resolve output references.
- Map values to downstream task inputs.
- Validate data types and schemas.
- Execute approved transformations.
- Generate resolved execution inputs.

### D. Artifact Manager

Responsibilities:
- Register artifacts.
- Store artifact metadata.
- Calculate and verify content hashes.
- Resolve storage locations.
- Manage downloads and uploads.
- Handle cross-device artifact transfers.
- Manage retention and cleanup.

### E. Execution Engine

Responsibilities:
- Dispatch tasks to the appropriate plugin.
- Pass resolved inputs to plugins.
- Capture execution results.
- Publish successful outputs.
- Report execution status.

### F. Result Store

Responsibilities:
- Persist task results.
- Maintain task output references.
- Store artifact metadata.
- Track execution provenance.
- Maintain execution history.

## 2.2 Architecture Diagram

```mermaid
flowchart TD
    A[User Goal] --> B[DAG Planner]
    B --> C[DAG Definition]

    C --> D[DAG Scheduler]
    D --> E[Ready Task Selection]

    E --> F[Data Resolver]
    F --> G[Input Contract Validator]

    G --> H[Execution Engine]
    H --> I[Plugin Dispatcher]

    I --> J[Local Device]
    I --> K[Android Device]
    I --> L[Remote Server]

    J --> M[Output Collector]
    K --> M
    L --> M

    M --> N[Output Validator]
    N --> O[Artifact Manager]
    O --> P[Result Store]

    P --> D

    O --> Q[Storage Backends]
    Q --> R[Local Filesystem]
    Q --> S[Remote Storage]
    Q --> T[Object Storage]
```

## 2.3 Component Ownership

| Component | Owns |
|---|---|
| Planner | DAG definition and contracts |
| Scheduler | Task states and execution order |
| Data Resolver | Input mapping and resolution |
| Artifact Manager | Artifact lifecycle and transfers |
| Execution Engine | Plugin invocation |
| Result Store | Persistent execution results |
| EventBus | Execution and transfer events |
| DeviceManager | Device availability and connectivity |

---

# 3. Core Data Model

The system must distinguish between four concepts:

1. Task definition
2. Task execution
3. Task output
4. Artifact reference

These must not be mixed together.

## 3.1 Task Definition

A task definition describes what should execute.

```json
{
  "task_id": "download_papers",
  "plugin": "browser",
  "action": "download",
  "inputs": {
    "urls": {
      "type": "array",
      "items": {
        "type": "string",
        "format": "uri"
      },
      "required": true
    }
  },
  "outputs": {
    "files": {
      "type": "array",
      "items": {
        "$ref": "FileReference"
      }
    }
  },
  "depends_on": [
    "search_papers"
  ]
}
```

Task definitions should be immutable once an execution begins. Modifications should create a new execution or task-definition version.

## 3.2 Input Binding

An input binding defines where a task obtains its input.

Example:

```json
{
  "task_id": "download_papers",
  "input_bindings": {
    "urls": {
      "source": {
        "task_id": "search_papers",
        "output": "papers",
        "selector": "$[*].pdf_url"
      }
    }
  }
}
```

Supported source types:

- Literal: Value provided directly by the planner.
- Task output: Value produced by an upstream task.
- Artifact: Reference to a registered artifact.
- Context: Explicitly provided execution context.
- Transform: Result of an approved transformation.

Do not allow arbitrary Python expressions or unrestricted code execution in binding definitions.

## 3.3 Task Execution Record

A task execution represents one actual attempt to execute a task.

```json
{
  "execution_id": "exec_001",
  "task_id": "download_papers",
  "attempt": 1,
  "status": "completed",
  "started_at": "2026-12-10T10:00:00Z",
  "completed_at": "2026-12-10T10:00:15Z",
  "input_snapshot_id": "input_001",
  "output_manifest_id": "manifest_001",
  "executor": {
    "device_id": "laptop_01",
    "plugin": "browser"
  }
}
```

Task IDs identify logical tasks. Execution IDs identify actual executions.

This distinction is necessary for retries, debugging, and provenance.

## 3.4 Task Output Manifest

Each successful execution publishes an output manifest.

```json
{
  "manifest_id": "manifest_001",
  "task_id": "download_papers",
  "execution_id": "exec_001",
  "version": 1,
  "outputs": {
    "files": {
      "type": "array",
      "value": [
        {
          "artifact_id": "artifact_001",
          "mime_type": "application/pdf",
          "size_bytes": 2048576,
          "sha256": "abc123..."
        }
      ]
    }
  },
  "created_at": "2026-12-10T10:00:15Z"
}
```

The manifest is the authoritative record of published task outputs.

---

# 4. Typed Input and Output Contracts

## 4.1 Why Contracts Are Necessary

Consider:

Task A produces:

```json
{
  "temperature": 25.4
}
```

Task B expects:

```json
{
  "image": "..."
}
```

The DAG dependency is valid from a scheduling perspective, but the data connection is invalid.

Therefore, dependency validation and contract validation must be separate.

## 4.2 Supported Data Types

Initial supported types:

| Type | Description |
|---|---|
| string | Text |
| integer | Whole number |
| number | Numeric value |
| boolean | True/false |
| object | Structured JSON |
| array | Collection |
| null | Explicit null |
| file_reference | Reference to a file |
| artifact_reference | Reference to stored content |
| stream_reference | Reference to a live or persisted stream |

Use JSON Schema or an equivalent schema system for structured data validation.

## 4.3 Schema Validation

Example output contract:

```json
{
  "type": "object",
  "required": ["papers"],
  "properties": {
    "papers": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["title", "pdf_url"],
        "properties": {
          "title": {
            "type": "string"
          },
          "pdf_url": {
            "type": "string",
            "format": "uri"
          }
        }
      }
    }
  }
}
```

The downstream input contract must be compatible with the upstream output.

Validation should happen at two stages:

1. Before execution: Validate the declared connection.
2. After upstream execution: Validate the actual produced data.

## 4.4 Schema Compatibility

Implement compatibility rules:

- Integer can be accepted where a number is expected.
- Required fields must exist.
- Optional fields may be absent.
- Nullable fields must explicitly permit null.
- Array element types must be compatible.
- File references must satisfy the required artifact contract.

Do not assume that two arbitrary JSON objects are compatible simply because both are objects.

---

# 5. Dataflow and Dependency Model

## 5.1 Separate Control and Data Dependencies

A control dependency means:

Task B cannot start until Task A completes.

A data dependency means:

Task B needs a specific output from Task A.

Represent these independently.

Example:

```json
{
  "task_id": "task_b",
  "depends_on": ["task_a"],
  "input_bindings": {
    "document": {
      "source": {
        "task_id": "task_a",
        "output": "pdf"
      }
    }
  }
}
```

A task may depend on another task without consuming its output.

## 5.2 Supported Dependency Patterns

### One-to-one

A produces one result, B consumes it.

### One-to-many

A produces a result consumed by B, C, and D.

### Many-to-one

Multiple upstream tasks contribute inputs to a downstream task.

### Fan-out

A produces an array and the scheduler creates multiple task instances.

### Fan-in

The scheduler waits for multiple task instances and aggregates their results.

### Conditional execution

A downstream task executes only when a declared condition is satisfied.

### Optional dependencies

A task can execute with or without an upstream result, provided its contract permits missing values.

## 5.3 Dynamic Fan-out

Example:

A search task returns 100 URLs.

The scheduler creates 100 download task instances, subject to concurrency limits.

```json
{
  "task_id": "download_paper",
  "execution_mode": "map",
  "foreach": {
    "source": "search_papers.outputs.papers"
  },
  "inputs": {
    "url": {
      "source": "$item.pdf_url"
    }
  },
  "max_concurrency": 5
}
```

Each instance should have a unique execution ID and a shared logical parent task ID.

The planner should declare the fan-out operation. The scheduler should instantiate it.

## 5.4 Aggregation

After all download operations complete:

```json
{
  "task_id": "summarize_papers",
  "inputs": {
    "documents": {
      "source": "download_paper.outputs.file",
      "aggregation": "collect"
    }
  }
}
```

The aggregator must preserve the relationship between each result and its original input.

Support:
- collect
- concatenate
- merge_objects
- custom registered aggregators

Custom aggregators must be registered and validated rather than accepting arbitrary planner-generated code.

---

# 6. Data Resolver Design

## 6.1 Responsibilities

The Data Resolver converts task input bindings into actual execution inputs.

Input:

- Task definition
- Input bindings
- Upstream output manifests
- Execution context

Output:

- Resolved input object
- Input snapshot
- Resolution metadata
- Validation result

## 6.2 Resolution Workflow

1. Read the downstream task definition.
2. Identify all declared input bindings.
3. Retrieve the required upstream output manifests.
4. Resolve referenced output fields.
5. Apply approved transformations.
6. Resolve artifact references if materialization is required.
7. Validate the final input against the input contract.
8. Create an immutable input snapshot.
9. Pass the resolved input to the Execution Engine.

## 6.3 Suggested Interface

```python
class DataResolver:

    async def resolve_inputs(
        self,
        task_id: str,
        execution_id: str,
        bindings: dict,
        execution_context: dict
    ) -> "ResolvedInputs":
        ...

    async def validate_inputs(
        self,
        inputs: dict,
        schema: dict
    ) -> "ValidationResult":
        ...

    async def resolve_reference(
        self,
        reference: dict
    ):
        ...

    async def create_input_snapshot(
        self,
        inputs: dict,
        provenance: dict
    ) -> str:
        ...
```

## 6.4 Resolution Result

```json
{
  "task_id": "download_papers",
  "execution_id": "exec_002",
  "resolved_inputs": {
    "urls": [
      "https://example.com/paper1.pdf",
      "https://example.com/paper2.pdf"
    ]
  },
  "provenance": {
    "urls": {
      "source_task": "search_papers",
      "source_output": "papers"
    }
  },
  "validation": {
    "valid": true
  }
}
```

## 6.5 Important Rule

The Data Resolver must never:

- Execute arbitrary shell commands.
- Execute unrestricted Python expressions.
- Read arbitrary filesystem paths from untrusted task definitions.
- Fetch arbitrary URLs without applying network access policies.
- Modify published upstream outputs.

---

# 7. Artifact Management System

## 7.1 Why Artifact Management Is Separate

Passing a 2 KB JSON object directly between tasks is inexpensive.

Passing a 2 GB video file through the scheduler or EventBus is not.

Therefore, use two transfer mechanisms:

**Inline data:** Small structured data is passed directly.

**Artifact references:** Large or binary content is stored and represented by metadata and a reference.

## 7.2 Artifact Reference

```json
{
  "artifact_id": "artifact_001",
  "version": 1,
  "type": "file",
  "mime_type": "application/pdf",
  "size_bytes": 2048576,
  "sha256": "abc123...",
  "storage_id": "storage_001",
  "availability": "local"
}
```

The artifact reference should not expose arbitrary filesystem paths to plugins.

## 7.3 Artifact Storage Backends

Create a common storage abstraction.

```python
class StorageBackend:

    async def put(self, source, metadata):
        ...

    async def get(self, artifact_id, destination):
        ...

    async def exists(self, artifact_id):
        ...

    async def delete(self, artifact_id):
        ...

    async def get_metadata(self, artifact_id):
        ...
```

Initial backends:

1. Local filesystem storage.
2. Remote server filesystem storage.
3. S3-compatible object storage.
4. Device-managed storage.

The Artifact Manager should not depend on a specific storage provider.

## 7.4 Artifact Registration Workflow

1. Plugin produces a file.
2. Execution Engine captures the output.
3. Artifact Manager calculates its SHA-256 hash.
4. Artifact Manager stores or registers the content.
5. Metadata is persisted.
6. The output manifest receives the artifact reference.
7. The task is marked completed only after output publication succeeds.

## 7.5 Cross-Device Transfer

Example:

A task runs on Android and produces an image. Another task runs on a remote GPU server and requires that image.

Workflow:

1. Android registers the image with the Artifact Manager.
2. The output manifest stores its artifact reference.
3. Scheduler selects the remote task.
4. Data Resolver identifies that the artifact is not accessible to the remote executor.
5. Artifact Manager obtains an authorized transfer route.
6. Remote executor downloads the artifact.
7. SHA-256 is verified.
8. Artifact is made available to the plugin.
9. Execution proceeds.

Never assume that two devices share the same filesystem.

## 7.6 Transfer Optimization

Implement:

- Content-addressed deduplication.
- Chunked transfers for large files.
- Transfer resumption.
- Hash verification.
- Compression when beneficial.
- Caching.
- Concurrent transfer limits.
- Transfer cancellation.

Transfer optimization should be introduced incrementally rather than complicating the first implementation.

---

# 8. Execution Lifecycle

## 8.1 Task State Machine

Suggested states:

```text
PENDING
  |
  v
WAITING_FOR_DEPENDENCIES
  |
  v
READY
  |
  v
RESOLVING_INPUTS
  |
  v
VALIDATING_INPUTS
  |
  v
DISPATCHED
  |
  v
RUNNING
  |
  v
COLLECTING_OUTPUTS
  |
  v
VALIDATING_OUTPUTS
  |
  v
PUBLISHING_OUTPUTS
  |
  v
COMPLETED
```

Failure states:

- BLOCKED
- FAILED
- CANCELLED
- TIMED_OUT
- RETRY_WAIT

A task must not be marked COMPLETED merely because its plugin returned successfully. Its outputs must also be validated and published.

## 8.2 Execution Algorithm

```python
async def execute_task(task_id):

    task = await task_store.get(task_id)

    await scheduler.validate_dependencies(task)

    await scheduler.set_state(
        task_id,
        "RESOLVING_INPUTS"
    )

    resolved = await data_resolver.resolve_inputs(
        task_id=task_id,
        execution_id=create_execution_id(),
        bindings=task.input_bindings,
        execution_context=task.execution_context
    )

    await scheduler.set_state(
        task_id,
        "VALIDATING_INPUTS"
    )

    await data_resolver.validate_inputs(
        resolved.inputs,
        task.input_schema
    )

    await scheduler.set_state(
        task_id,
        "DISPATCHED"
    )

    result = await execution_engine.dispatch(
        task=task,
        inputs=resolved.inputs
    )

    await scheduler.set_state(
        task_id,
        "COLLECTING_OUTPUTS"
    )

    outputs = await output_collector.collect(result)

    await output_validator.validate(
        outputs,
        task.output_schema
    )

    manifest = await artifact_manager.publish_outputs(
        task=task,
        outputs=outputs
    )

    await result_store.commit_outputs(manifest)

    await scheduler.set_state(
        task_id,
        "COMPLETED"
    )
```

The actual implementation should use explicit execution records, transactional publication, cancellation handling, and structured exceptions.

---

# 9. EventBus Integration

Your existing EventBus should communicate lifecycle events, not transport large task payloads.

Suggested events:

| Event | Purpose |
|---|---|
| task.ready | Task is ready |
| task.inputs.resolved | Inputs resolved |
| task.inputs.validation_failed | Input contract failed |
| task.dispatched | Execution dispatched |
| task.started | Plugin started |
| task.outputs.produced | Plugin returned outputs |
| task.outputs.published | Output manifest committed |
| task.completed | Execution completed |
| task.failed | Execution failed |
| artifact.registered | New artifact registered |
| artifact.transfer.started | Transfer started |
| artifact.transfer.completed | Transfer completed |
| artifact.transfer.failed | Transfer failed |

Events should contain identifiers and metadata, not entire large files.

Example:

```json
{
  "event": "task.outputs.published",
  "execution_id": "exec_001",
  "task_id": "download_papers",
  "manifest_id": "manifest_001",
  "timestamp": "2026-12-10T10:00:15Z"
}
```

The EventBus should not become the authoritative result store. Events may be delivered more than once, so consumers must be idempotent.

---

# 10. Failure Handling and Recovery

## 10.1 Upstream Failure

If Task A fails, Task B should not execute when B requires A's output.

Possible policies:

- Block downstream tasks.
- Retry upstream execution.
- Use a declared fallback output.
- Skip optional downstream tasks.
- Cancel the dependent execution graph.

The default should be to block downstream tasks.

## 10.2 Partial Output Failure

Consider a task that produces three files but fails while uploading the third.

Do not publish an incomplete output manifest unless the task explicitly supports partial success.

Use staging:

1. Collect outputs.
2. Upload artifacts to temporary storage.
3. Verify all outputs.
4. Commit the output manifest.
5. Mark the task completed.

If publication fails, clean up temporary objects or retain them for recovery according to a defined policy.

## 10.3 Retry Semantics

Every attempt should have a separate execution ID.

A retry must not silently overwrite the output manifest of a previous successful execution.

Recommended policies:

- Retry transient network failures.
- Retry temporary device unavailability.
- Do not automatically retry invalid input errors.
- Do not automatically retry permission errors.
- Use exponential backoff.
- Apply retry limits.

## 10.4 Idempotency

For operations with external side effects, use idempotency keys.

Example:

```json
{
  "idempotency_key": "run_001:task_002:download",
  "operation": "download"
}
```

A retry should not create duplicate external effects unnecessarily.

---

# 11. Provenance and Observability

Every downstream input should be traceable to its origin.

Example:

```text
User Goal
  |
  v
search_papers
  |
  | output: papers
  v
download_papers
  |
  | output: pdf_files
  v
extract_text
  |
  | output: extracted_text
  v
summarize
```

For every resolved input, record:

- Consumer task ID.
- Consumer execution ID.
- Input field.
- Source task ID.
- Source execution ID.
- Source output name.
- Source artifact ID, if applicable.
- Transformation applied.
- Resolution timestamp.

This will be particularly useful for your PAI trace/debugging system.

When something fails, you should be able to inspect the complete chain:

User Goal → DAG Plan → Task Execution → Output Manifest → Input Mapping → Downstream Execution → Final Result.

---

# 12. Security Considerations

Because PAI executes tasks across different devices, data transfer must be treated as a security boundary.

Required controls:

1. Authenticate every device.
2. Authorize artifact access per execution.
3. Use encrypted network transport.
4. Use short-lived artifact download credentials or authenticated transfer endpoints.
5. Never expose unrestricted filesystem paths to plugins.
6. Validate uploaded file metadata and actual content.
7. Enforce maximum artifact sizes.
8. Apply storage quotas.
9. Prevent path traversal.
10. Restrict network destinations to prevent SSRF.
11. Keep secrets outside task inputs and output manifests unless explicitly required.
12. Audit cross-device artifact access.
13. Validate that a task can only access artifacts explicitly granted to it.
14. Treat plugin outputs and external documents as untrusted data.

An artifact ID is an identifier, not an authorization credential.

---

# 13. Persistence Model

Recommended logical entities:

| Entity | Purpose |
|---|---|
| dag_executions | Overall graph executions |
| task_definitions | Logical task definitions |
| task_executions | Individual execution attempts |
| task_dependencies | Control dependencies |
| input_bindings | Output-to-input mappings |
| input_snapshots | Resolved execution inputs |
| output_manifests | Published task outputs |
| artifacts | Artifact metadata |
| artifact_locations | Storage backend locations |
| artifact_transfers | Cross-device transfer records |
| execution_events | Lifecycle event history |

Use relational persistence for execution metadata and references.

Store large binary data separately in filesystem or object storage.

The initial implementation can use your existing database layer. Do not introduce a new database solely for artifact metadata unless scale requires it.

---

# 14. API and Interface Design

The following are proposed internal interfaces, not necessarily public HTTP endpoints.

## Data Resolver

```python
resolve_inputs(task_id, execution_id)
validate_inputs(inputs, schema)
resolve_reference(reference)
create_input_snapshot(inputs, provenance)
```

## Artifact Manager

```python
register_artifact(source, metadata)
get_artifact(artifact_id)
resolve_artifact(artifact_id, executor)
transfer_artifact(artifact_id, destination_device)
verify_artifact(artifact_id)
delete_artifact(artifact_id)
```

## Output Collector

```python
collect(plugin_result)
validate_outputs(outputs, schema)
publish_outputs(task, execution_id, outputs)
```

## Scheduler

```python
get_ready_tasks(dag_execution_id)
mark_task_completed(task_id, manifest_id)
mark_task_failed(task_id, error)
retry_task(task_id)
cancel_task(task_id)
```

All interfaces should use typed request and response models.

---

# 15. Recommended Package Structure

Adapt this to your existing repository structure rather than duplicating existing services.

```text
ai_personal_agent/
    core/
        dag/
            planner/
            scheduler/
            models/
            dependency_graph.py

        dataflow/
            resolver.py
            bindings.py
            transformations.py
            aggregation.py
            validators.py
            schemas.py

        artifacts/
            manager.py
            models.py
            registry.py
            hashing.py
            transfer.py
            caching.py

            storage/
                base.py
                local.py
                remote.py
                object_storage.py

        execution/
            engine.py
            dispatcher.py
            output_collector.py
            execution_context.py

        provenance/
            tracker.py
            lineage.py

        events/
            event_bus.py
            task_events.py

        persistence/
            repositories/
                task_repository.py
                artifact_repository.py
                manifest_repository.py
                execution_repository.py
```

This is a logical organization. Reuse existing implementations of EventBus, DeviceManager, persistence, and plugin interfaces wherever possible.

---

# 16. Implementation Roadmap

Implement this in phases.

## Phase 1 — Basic Dataflow

Goal: Make one task's output available to another task.

Implement:
- Typed task input/output definitions.
- Explicit input bindings.
- Data Resolver.
- Output manifests.
- Basic schema validation.
- Task output persistence.
- Dependency-aware scheduling.

Acceptance criteria:
- Task A produces JSON.
- Task B receives the mapped output.
- Invalid mappings are rejected.
- Task B never executes before required outputs are available.

## Phase 2 — Artifact Management

Goal: Support files and large data.

Implement:
- Artifact references.
- Local filesystem storage.
- Artifact registry.
- SHA-256 verification.
- Output publication.
- Input materialization.

Acceptance criteria:
- Task A produces a PDF.
- Task B receives its artifact reference.
- Task B can access the PDF without the scheduler transporting its bytes.
- Corrupted artifacts are rejected.

## Phase 3 — Multi-Device Dataflow

Goal: Transfer artifacts between devices.

Implement:
- Device-aware artifact locations.
- Authenticated transfer service.
- Chunked transfers.
- Resumable uploads/downloads.
- Transfer status tracking.
- Device availability checks.

Acceptance criteria:
- Android produces an image.
- Remote server receives it.
- Hash verification succeeds.
- Task executes successfully on the remote server.

## Phase 4 — Advanced DAG Operations

Goal: Support complex dataflow.

Implement:
- Fan-out.
- Fan-in.
- Aggregation.
- Conditional execution.
- Registered transformations.
- Optional inputs.
- Dynamic task instances.

Acceptance criteria:
- One search task generates multiple downloads.
- Downloads execute concurrently within configured limits.
- Aggregation waits for required tasks.
- Summarization receives all expected documents.

## Phase 5 — Reliability and Observability

Goal: Make the system production-ready.

Implement:
- Retry semantics.
- Idempotency.
- Transactional output publication.
- Provenance tracking.
- Artifact cleanup.
- Execution replay.
- Dataflow debugging tools.

Acceptance criteria:
- Failed executions do not expose incomplete manifests.
- Retries do not overwrite successful historical executions.
- Every downstream input has traceable provenance.
- Failed transfers can resume safely.

---

# 17. Testing Strategy

## Unit Tests

- Input binding resolution.
- Nested field extraction.
- Array selectors.
- Schema validation.
- Artifact registration.
- Hash calculation.
- Storage backend behavior.
- Transformation validation.

## Integration Tests

- Task A JSON → Task B JSON.
- Task A file → Task B file.
- Multiple upstream tasks → one downstream task.
- Fan-out and aggregation.
- Artifact upload and download.
- Cross-device transfer.

## Failure Tests

- Upstream task failure.
- Missing output field.
- Incompatible types.
- Corrupted artifact.
- Device disconnect during transfer.
- Storage backend unavailable.
- Partial upload.
- Duplicate events.
- Duplicate execution requests.
- Retry after timeout.

## Performance Tests

Measure:

- Data resolution latency.
- Artifact registration throughput.
- Transfer throughput.
- Storage overhead.
- Memory consumption.
- Concurrent task execution.
- Scheduler overhead.

Large files should never be loaded entirely into memory merely to pass them between tasks.

---

# 18. Architectural Decisions

The following decisions are recommended for the first implementation.

| Decision | Recommendation |
|---|---|
| Task communication | Explicit data bindings |
| Control dependencies | Separate from data dependencies |
| Schema system | JSON Schema |
| Small data | Inline structured values |
| Large data | Artifact references |
| Artifact identity | UUID + SHA-256 |
| Persistence | Existing relational database |
| Binary storage | Local filesystem initially |
| Remote transfer | Authenticated HTTP-based transfer |
| Execution metadata | Immutable execution records |
| Output publication | Manifest-based commit |
| EventBus | Metadata and lifecycle events |
| Transformations | Registered, validated operations |
| Cross-device access | Artifact Manager |
| Retry model | Separate execution attempts |
| Provenance | Input/output lineage |

---

# 19. Final Architectural Recommendation

The most important architectural decision is to avoid making plugins responsible for communicating with one another.

A plugin should only need to:

1. Receive its declared inputs.
2. Execute its action.
3. Return its declared outputs.

Everything else should be handled by the execution infrastructure.

The desired execution contract is:

```text
              DAG PLANNER
                   |
                   v
             DAG SCHEDULER
                   |
                   v
              DATA RESOLVER
                   |
                   v
            INPUT VALIDATOR
                   |
                   v
             EXECUTION ENGINE
                   |
                   v
                 PLUGIN
                   |
                   v
             OUTPUT COLLECTOR
                   |
                   v
             OUTPUT VALIDATOR
                   |
                   v
             ARTIFACT MANAGER
                   |
                   v
             OUTPUT MANIFEST
                   |
                   v
              RESULT STORE
                   |
                   v
              DAG SCHEDULER
```

This creates a clean separation between planning, scheduling, data movement, storage, and execution.

**The resulting system is a typed dataflow execution engine, not merely a task scheduler.**

It provides the foundation for complex multi-device workflows, remote execution, parallel task graphs, large-file processing, reproducibility, and end-to-end debugging in PAI.