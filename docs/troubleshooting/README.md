# Troubleshooting

There is no stand-alone troubleshooting guide yet. Each guide keeps its own section; this page lists them so you can find the right one.

| Problem area | Where |
|---|---|
| Cloud server (PAI-managed device) will not start or behaves oddly | [user_guides/cloud-infa-integration.md](../user_guides/cloud-infa-integration.md#troubleshooting) |
| Google Cloud VM deployment | [installation/deploy-gcp.md](../installation/deploy-gcp.md#troubleshooting) |
| Local model (vLLM, Ollama, ...) | [installation/local-models.md](../installation/local-models.md#troubleshooting) |
| Automatic updates and a lost or rotated signing key | [installation/update-setup.md](../installation/update-setup.md#troubleshooting), [Rotating or losing the key](../installation/update-setup.md#rotating-or-losing-the-key) |
| A CI check failed | [developer_guides/ci-workflows.md](../developer_guides/ci-workflows.md#reading-a-failure) |
| A test fails or is flaky | [developer_guides/testing.md](../developer_guides/testing.md#lessons-from-ci-failures), [Reproducing a flaky test](../developer_guides/testing.md#reproducing-a-flaky-test) |
| "Why did this request fail?" on a running stack | [api_reference/test.md](../api_reference/test.md) section 8 (tracing and causal analysis); the `/why` command in the app |
