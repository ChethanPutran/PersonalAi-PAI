import asyncio

from pai.observability.system_stats import (SystemSampler, classify, metrics_url, parse_gpus, parse_vllm_metrics)


def test_parse_gpus():
    g = parse_gpus("0, NVIDIA RTX A6000, 100, 27635, 49140, 45, 105.36, 300.00\nbad line\\n")
    assert g == [] or g[0]["index"] == 0
    g = parse_gpus("0, NVIDIA RTX A6000, 100, 27635, 49140, 45, 105.36, 300.00\n1, X, [N/A], 1, 2, 3, [N/A], [N/A]\n")
    assert g[0]["utilization_percent"] == 100 and g[0]["memory_total_mb"] == 49140
    assert g[1]["utilization_percent"] is None and g[1]["power_w"] is None


def test_parse_vllm_metrics():
    text = 'vllm:num_requests_running{model_name="m"} 2.0\nvllm:num_requests_waiting{model_name="m"} 0.0\nvllm:gpu_cache_usage_perc{model_name="m"} 0.25\n# HELP x\n'
    m = parse_vllm_metrics(text)
    assert m == {"requests_running": 2.0, "requests_waiting": 0.0, "kv_cache_percent": 25.0}


def test_metrics_url():
    assert metrics_url("http://h:8001/v1") == "http://h:8001/metrics"
    assert metrics_url("http://h:8001/v1/") == "http://h:8001/metrics"


def test_classify():
    assert classify("python -m vllm.entrypoints", 5, 1) == "LLM server"
    assert classify("anything", 1, 1) == "PAI backend"
    assert classify("pai-device run", 5, 1) == "Device agent"
    assert classify("bash", 5, 1) is None


def test_sample_never_raises_and_has_the_shape():
    s = SystemSampler()
    out = asyncio.run(s.sample(None))
    assert set(out) >= {"cpu", "memory", "gpus", "llm_server", "components"}
    assert out["llm_server"] is None
    assert any(c["name"] == "PAI backend" for c in out["components"])


def test_safe_command_hides_secrets_and_truncates():
    from pai.observability.system_stats import safe_command
    s = safe_command("vllm serve m --api-key sk-123 --token=abc --port 8001")
    assert "sk-123" not in s and "abc" not in s and "--port 8001" in s
    assert len(safe_command("x" * 500)) == 200


def test_components_carry_per_process_details():
    out = asyncio.run(SystemSampler().sample(None))
    me = next(c for c in out["components"] if c["name"] == "PAI backend")
    assert me["details"] and {"pid", "command", "cpu_percent", "rss_mb", "threads"} <= set(me["details"][0])


def test_health_reports_every_component_and_never_raises():
    from types import SimpleNamespace
    from pai.observability.component_health import collect_health
    out = asyncio.run(collect_health(SimpleNamespace(), None, {}))     # an empty orchestrator: every probe degrades to unknown
    ids = {c["id"] for c in out}
    assert {"event_bus", "task_manager", "voice", "database", "devices", "llm_server"} <= ids
    assert all(c["status"] in ("ok", "degraded", "down", "unknown") for c in out)


def test_llm_server_health_reads_the_probe():
    from pai.observability.component_health import collect_health
    view = {"llm_server": {"reachable": True, "model": "m", "metrics": {"requests_running": 1, "requests_waiting": 0, "kv_cache_percent": 95}}}
    from types import SimpleNamespace
    c = next(x for x in asyncio.run(collect_health(SimpleNamespace(), None, view)) if x["id"] == "llm_server")
    assert c["status"] == "degraded" and c["details"]["KV cache used"] == "95 %"
    down = next(x for x in asyncio.run(collect_health(SimpleNamespace(), None, {"llm_server": {"reachable": False}})) if x["id"] == "llm_server")
    assert down["status"] == "down"
