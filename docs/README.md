# PAI documentation

This folder holds user-facing and operational documentation. Engineering designs, architecture, specifications, plans and
decision records live in [`../design_docs/`](../design_docs/INDEX.md) ([ADR-0005](../design_docs/99_architecture_decisions/ADR-0005-engineering-designs-live-in-design-docs.md)).
The project overview and quick start are in the [root README](../README.md).

## Sections

| Section | What it holds | Documents |
|---|---|---|
| [getting_started/](getting_started/) | Run PAI from source on your own machine | [local-development.md](getting_started/local-development.md): the server, the device agent, the Linux desktop app and the Android app, tests, trying the update system without a release, the lockfile, what to do before a PR. The longer version of the README quick start. |
| [installation/](installation/) | Setup, configuration, deployment and environment | [configuration-and-secrets.md](installation/configuration-and-secrets.md): where each setting lives, which secrets the server needs and how to generate them. [deploy-gcp.md](installation/deploy-gcp.md): deploy on a Google Cloud VM with HTTPS (marked experimental in the README). [update-setup.md](installation/update-setup.md): signing key, per-component settings and a test release for automatic updates. [local-models.md](installation/local-models.md): serve a local model (vLLM, Ollama, llama.cpp, LM Studio, SGLang) and point PAI at it. [backups.md](installation/backups.md): what a backup holds, scheduling, and restoring with `pai-restore-backup` (backend stopped). |
| [user_guides/](user_guides/) | Feature guides for people using PAI | [cloud-infa-integration.md](user_guides/cloud-infa-integration.md): the PAI-managed cloud server (a container running `pai-device`): what the user gets, operator setup, operating it, limits. |
| [developer_guides/](developer_guides/) | Contributing, tests and CI | [contribution.md](developer_guides/contribution.md): branching and pull request workflow. [testing.md](developer_guides/testing.md): how to run the tests, known stale tests, lessons from CI failures. [ci-workflows.md](developer_guides/ci-workflows.md): what each GitHub Actions workflow does and how to read a failure. |
| [api_reference/](api_reference/) | HTTP interface usage | [test.md](api_reference/test.md): drive and check a running backend over plain HTTP: login and the device header, channels, device switches, plugins, file transfer, chat and tasks, watches, traces. Response shapes are as the dev stack returned them. |
| [troubleshooting/](troubleshooting/README.md) | Failures and recovery | Index of the troubleshooting sections that live inside the guides above. |

## Where did the engineering documents go?

Moved to `design_docs/` on 2026-12-11: task references and typed dataflow designs, the shell-script planner design, channels design and work items,
the camera awareness plan, the capability map status and the routines/handoff/integrations plan. Start at
[`design_docs/INDEX.md`](../design_docs/INDEX.md).

## Rules for this folder

- Put a document in the section that matches its main purpose. A design, specification, plan or decision record goes to `design_docs/`, not here.
- Register every new document in the table above. Run `python3 design_docs/validate.py` (it also checks links in this folder).
