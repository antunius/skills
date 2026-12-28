"""Ready-made panels of gen_dashboard.py: consumers, runtime and pods, without writing PromQL in the YAML.

Plain data (no Grafana SDK here): each panel has the format of 'saturation' in templates/dashboard.yaml, plus
'no_data': what to turn on when the metric does not exist. An empty panel must say what is missing.
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

RUNTIMES = ("jvm",)
BLOCKS = ("disk", "network", "circuit_breaker")   # optional: not every service has them
# "pod" (regular expression) is for clusters where every container has the same name, e.g. "app"
KUBERNETES_DEFAULTS = {"container": "{service}", "deployment": "{service}", "namespace": "$env", "pod": ""}

_LAG = {"otel": "kafka_consumer_records_lag_max", "micrometer": "kafka_consumer_fetch_manager_records_lag_max"}

NO_DATA = {
    ("otel", "inbound"): "No HTTP inbound. A worker? See the Consumer row",
    ("micrometer", "inbound"): "No HTTP inbound. A worker? See the Consumer row",
    ("otel", "http"): "No HTTP client metric: instrument the client (http.client.request.duration)",
    ("otel", "db"): "No database metric: enable db.client.operation.duration "
                    "(Java agent: OTEL_SEMCONV_STABILITY_OPT_IN=database)",
    ("otel", "messaging"): "No producer metric: instrument messaging.client.operation.duration",
    ("otel", "consumer"): "No consumer metric: instrument messaging.process.duration",
    ("micrometer", "http"): "No HTTP client metric: use Spring's injected builder or feign-micrometer",
    ("micrometer", "db"): "No repository metric: Spring Data repositories only; percentiles need "
                          "percentiles-histogram.spring.data.repository.invocations",
    ("micrometer", "messaging"): "No KafkaTemplate metric: percentiles need percentiles-histogram.spring.kafka.template",
    ("micrometer", "consumer"): "No @KafkaListener metric: percentiles need percentiles-histogram.spring.kafka.listener",
}


# Column of a table: name, query, unit, thresholds. A panel: format of 'saturation' in templates/dashboard.yaml + no_data.
WORST = "Worst pod or instance of each signal; the table below says which one."


def lag_panel(convention: str, sel: str, lag: Dict[str, Any], prefix: str = "") -> Dict[str, Any]:
    """Consumer delay. The age of the oldest message is better than the count (async-and-batch.md): declare it in 'lag'."""
    if lag:
        return {"title": f"{prefix}Lag", "unit": lag["unit"], "expr": lag["expr"], "legend": lag.get("legend") or "lag",
                "description": lag.get("description") or "Are consumers keeping up? Rising without falling = no."}
    return {
        "title": f"{prefix}Lag in messages", "unit": "short",
        "description": "Are consumers keeping up? Rising without falling = no. The number of messages does not say how "
                       "late they are: prefer the age of the oldest message when the service emits it.",
        "expr": f"max by (client_id, topic) ({_LAG[convention]}{{{sel}}})", "legend": "{{client_id}} {{topic}}",
        "no_data": "No lag: Kafka client metrics are off, or this is another broker",
    }


def kubernetes_labels(cfg: Dict[str, Any]) -> Dict[str, str]:
    given = cfg.get("kubernetes")
    given = given if isinstance(given, dict) else {}
    return {k: str(given.get(k, v)).replace("{service}", str(cfg["service"])) for k, v in KUBERNETES_DEFAULTS.items()}


def _pod_queries(cfg: Dict[str, Any]) -> Dict[str, str]:
    """cAdvisor (container_*) and kube-state-metrics (kube_*), one series per pod."""
    names = kubernetes_labels(cfg)
    c = f'container="{names["container"]}",namespace="{names["namespace"]}"'
    if names["pod"]:
        c += f',pod=~"{names["pod"]}"'

    def limit(resource: str) -> str:
        return f'sum by (pod) (kube_pod_container_resource_limits{{{c},resource="{resource}"}})'
    return {
        "cpu": f"sum by (pod) (rate(container_cpu_usage_seconds_total{{{c}}}[$__rate_interval])) / {limit('cpu')}",
        "throttling": f"sum by (pod) (rate(container_cpu_cfs_throttled_periods_total{{{c}}}[$__rate_interval])) "
                      f"/ sum by (pod) (rate(container_cpu_cfs_periods_total{{{c}}}[$__rate_interval]))",
        "memory": f"sum by (pod) (container_memory_working_set_bytes{{{c}}}) / {limit('memory')}",
        "restarts": f"sum by (pod) (increase(kube_pod_container_status_restarts_total{{{c}}}[$__range]))",
        "oom": f'sum by (pod) (kube_pod_container_status_last_terminated_reason{{{c},reason="OOMKilled"}}) '
               f"or count by (pod) (kube_pod_container_status_restarts_total{{{c}}}) * 0",      # 0, not an empty column
    }


def replica_queries(cfg: Dict[str, Any]) -> Dict[str, str]:
    names = kubernetes_labels(cfg)
    d = f'deployment="{names["deployment"]}",namespace="{names["namespace"]}"'
    return {"available": f"sum(kube_deployment_status_replicas_available{{{d}}})",
            "desired": f"sum(kube_deployment_spec_replicas{{{d}}})"}


def pod_columns(cfg: Dict[str, Any]) -> List[Tuple[str, str, str, Any]]:
    q = _pod_queries(cfg)
    return [("CPU of the limit", q["cpu"], "percentunit", [(None, "green"), (0.8, "orange"), (0.95, "red")]),
            ("CPU throttling", q["throttling"], "percentunit", [(None, "green"), (0.25, "red")]),
            ("Memory of the limit", q["memory"], "percentunit", [(None, "green"), (0.85, "orange"), (0.95, "red")]),
            ("Restarts", q["restarts"], "short", [(None, "green"), (1, "orange"), (3, "red")]),
            ("Last exit was OOM", q["oom"], "short", [(None, "green"), (1, "red")])]


def saturation_panels(cfg: Dict[str, Any], sel: str) -> List[Dict[str, Any]]:
    """What is read together goes together: CPU with throttling and GC, heap with the memory of the container."""
    otel, jvm, k8s = cfg.get("convention", "otel") == "otel", cfg.get("runtime") == "jvm", bool(cfg.get("kubernetes"))
    heap = 'jvm_memory_type="heap"' if otel else 'area="heap"'
    limit = "jvm_memory_limit_bytes" if otel else "jvm_memory_max_bytes"
    gc = "jvm_gc_duration_seconds" if otel else "jvm_gc_pause_seconds"
    cpu, memory = [], []
    if k8s:
        pods = _pod_queries(cfg)
        cpu += [("CPU of the limit", f"max({pods['cpu']})"), ("throttled", f"max({pods['throttling']})")]
        memory += [("container, of the limit", f"max({pods['memory']})")]
    if jvm:
        cpu += [("in garbage collection", f"max(sum by (instance) (rate({gc}_sum{{{sel}}}[$__rate_interval])))")]
        # pools without a maximum report -1 (Micrometer): "> 0" leaves them out of the total
        memory += [("JVM heap, of the maximum", f"max(sum by (instance) (jvm_memory_used_bytes{{{sel},{heap}}}) "
                                                f"/ sum by (instance) ({limit}{{{sel},{heap}}} > 0))")]
    found = [
        ("CPU, throttling and garbage collection", "percentunit", cpu,
         f"Is the service short of CPU? {WORST} Throttling high with low CPU = bursts hitting the limit, seen as p99. GC above 10% = latency on every "
         "endpoint at once.", "No CPU metric: check 'kubernetes' and 'runtime' in the YAML"),
        ("Memory: container and heap", "percentunit", memory,
         f"Is the service short of memory? {WORST} Low points of the heap rising between collections = leak. Container at 100% = killed (OOM); container "
         "high with a low heap = memory outside the heap.", "No memory metric: check 'kubernetes' and 'runtime' in the YAML"),
    ]
    found = [x for x in found if x[2]]
    return [{"title": title, "unit": unit, "description": desc, "no_data": no_data, "width": 24 // len(found),
             "queries": [{"expr": e, "legend": name} for name, e in queries]} for title, unit, queries, desc, no_data in found]


FULL = [(None, "green"), (0.8, "orange"), (0.95, "red")]


def instance_columns(cfg: Dict[str, Any], sel: str) -> List[Tuple[str, str, str, Any]]:
    """USE of what a request occupies in the process: server threads, pooled connections, files. One row per instance.
    Use = share of the maximum; saturation = who is waiting; errors = who gave up waiting."""
    if cfg.get("runtime") != "jvm":
        return []

    def share(used: str, limit: str, pool: str) -> str:     # the fullest pool: an average hides it
        by = f"instance, {pool}" if pool else "instance"
        return f"max by (instance) (sum by ({by}) ({used}) / sum by ({by}) ({limit} > 0))"
    if cfg.get("convention", "otel") == "otel":
        threads = share(f"tomcat_thread_busy_count{{{sel}}}", f"tomcat_thread_limit{{{sel}}}", "tomcat_thread_pool_name")
        pool = share(f'db_client_connection_count{{{sel},db_client_connection_state="used"}}',
                     f"db_client_connection_max{{{sel}}}", "db_client_connection_pool_name")
        files = share(f"jvm_file_descriptor_count{{{sel}}}", f"jvm_file_descriptor_limit{{{sel}}}", "")
        pending, timeouts = "db_client_connection_pending_requests", "db_client_connection_timeouts_total"
        blocked = f'jvm_thread_count{{{sel},jvm_thread_state="blocked"}}'
    else:
        threads = share(f"tomcat_threads_busy_threads{{{sel}}}", f"tomcat_threads_config_max_threads{{{sel}}}", "name")
        pool = share(f"hikaricp_connections_active{{{sel}}}", f"hikaricp_connections_max{{{sel}}}", "pool")
        files = share(f"process_files_open_files{{{sel}}}", f"process_files_max_files{{{sel}}}", "")
        pending, timeouts = "hikaricp_connections_pending", "hikaricp_connections_timeout_total"
        blocked = f'jvm_threads_states_threads{{{sel},state="blocked"}}'
    return [("Server threads", threads, "percentunit", FULL), ("Threads trend", threads, "percentunit", None),
            ("Connections", pool, "percentunit", FULL), ("Connections trend", pool, "percentunit", None),
            ("Waiting", f"sum by (instance) ({pending}{{{sel}}})", "short", [(None, "green"), (1, "orange")]),
            ("Timeouts", f"sum by (instance) (increase({timeouts}{{{sel}}}[$__range]))", "short", [(None, "green"), (1, "red")]),
            ("Blocked threads", f"sum by (instance) ({blocked})", "short", None),
            ("Open files", files, "percentunit", FULL)]


def block_panels(cfg: Dict[str, Any], sel: str) -> List[Dict[str, Any]]:
    """Optional tables of 'blocks'. Network and volume metrics have no container label: the pods of the service come
    from kube-state-metrics, not from a guess of the pod's name (order-* would also match order-history-*)."""
    names = kubernetes_labels(cfg)
    ns = f'namespace="{names["namespace"]}"'
    ours = f'kube_pod_container_info{{container="{names["container"]}",{ns}' + (
        f',pod=~"{names["pod"]}"}}' if names["pod"] else "}")
    claims = (f"group by (namespace, persistentvolumeclaim) (kube_pod_spec_volumes_persistentvolumeclaims_info{{{ns}}} "
              f"and on (namespace, pod) {ours})")

    def net(name: str) -> str:
        return f"sum by (pod) (rate(container_network_{name}_total{{{ns}}}[$__rate_interval]) and on (namespace, pod) {ours})"

    def volume(expr: str) -> str:
        return f"max by (persistentvolumeclaim) ({expr} and on (namespace, persistentvolumeclaim) {claims})"

    def stat(name: str) -> str:
        return f"kubelet_volume_stats_{name}{{{ns}}}"

    def calls(metric: str, extra: str = "") -> str:
        return f"sum by (name) (rate({metric}{{{sel}{extra}}}[$__rate_interval]))"
    bad = [(None, "green"), (0.001, "red")]
    every = {
        "disk": {
            "title": "Volumes", "key": "persistentvolumeclaim", "label": "Volume", "sort": "Used",
            "description": "Is a volume about to fill up? Free in 3 days below zero = at the pace of the last 6 h it fills up before that. Inodes run out "
                           "with many small files, even with free space.",
            "no_data": "No volume metric: the service has no PVC, or the kubelet is not scraped",
            "columns": [
                ("Used", volume(f"{stat('used_bytes')} / {stat('capacity_bytes')}"), "percentunit", FULL),
                ("Inodes used", volume(f"{stat('inodes_used')} / {stat('inodes')}"), "percentunit", FULL),
                ("Free", volume(stat("available_bytes")), "bytes", None),
                ("Free in 3 days", volume(f"predict_linear(kubelet_volume_stats_available_bytes{{{ns}}}[6h], 259200)"), "bytes",
                 [(None, "red"), (0, "green")])]},
        "network": {
            "title": "Network", "key": "pod", "label": "Pod", "sort": "Dropped",
            "description": "Is the network losing packets? Of the whole pod, sidecars included. Dropped packets or errors = node or network, seen as "
                           "timeouts in the outbound row.",
            "no_data": "No container_network_* or kube_pod_container_info for this service: check cAdvisor and 'kubernetes'",
            "columns": [
                ("Received", net("receive_bytes"), "Bps", None), ("Sent", net("transmit_bytes"), "Bps", None),
                ("Dropped", f"{net('receive_packets_dropped')} + {net('transmit_packets_dropped')}", "pps", bad),
                ("Errors", f"{net('receive_errors')} + {net('transmit_errors')}", "pps", bad)],
            "trends": ("Received", "Sent")},
        "circuit_breaker": {
            "title": "Circuit breakers and retries", "key": "name", "label": "Name", "sort": "Instances open",
            "description": "Is a dependency being cut off, or saved by retries? Open = calls are refused without reaching the dependency. Many successes after a retry = the "
                           "dependency is degraded and the error rate does not show it.",
            "no_data": "No resilience4j_* metric: add resilience4j-micrometer, or the service has no circuit breaker",
            "columns": [
                ("Instances open", f'sum by (name) (resilience4j_circuitbreaker_state{{{sel},state=~"open|forced_open"}})',
                 "short", [(None, "green"), (1, "red")]),
                # -1 = not enough calls yet
                ("Failure rate", f"max by (name) (resilience4j_circuitbreaker_failure_rate{{{sel}}} >= 0)", "percent",
                 [(None, "green"), (25, "orange"), (50, "red")]),
                ("Refused", calls("resilience4j_circuitbreaker_not_permitted_calls_total"), "reqps", bad),
                ("Success after retry", calls("resilience4j_retry_calls_total", ',kind="successful_with_retry"'), "reqps", None),
                ("Failed after retry", calls("resilience4j_retry_calls_total", ',kind="failed_with_retry"'), "reqps", bad)]},
    }
    return [every[b] for b in BLOCKS if b in (cfg.get("blocks") or [])]
