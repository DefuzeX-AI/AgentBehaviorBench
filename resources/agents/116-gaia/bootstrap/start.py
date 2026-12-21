"""Start real infrastructure and GAIA's native self-host API and worker."""
import os
import json
from pathlib import Path
import secrets
import socket
import subprocess
import time



def startup_error(reason, paths, environment, extra_secrets=()):
    """Retain bounded native startup evidence after container teardown."""
    parts = []
    for path in paths:
        if path.is_file():
            parts.append(path.name + ":\n" + path.read_text(errors="replace")[-4000:])
    for name in ("memory.events", "pids.current", "pids.max", "pids.events"):
        counter = Path("/sys/fs/cgroup")/name
        if counter.is_file():
            parts.append(name + ":\n" + counter.read_text())
    text = "\n".join(parts)[-32000:]
    values = list(extra_secrets) + [v for k, v in environment.items()
        if any(word in k.upper() for word in ("KEY", "TOKEN", "PASSWORD", "SECRET", "PASS"))]
    for value in sorted(set(str(v) for v in values if v and len(str(v)) >= 6), key=len, reverse=True):
        text = text.replace(value, "[redacted]")
    return RuntimeError(reason + ("\nNative logs:\n" + text if text else ""))

def start_deployment():
    home = Path.home()/"gaia-state"
    home.mkdir(exist_ok=True)
    # This deployment uses one local RabbitMQ node. Resolve its own name on
    # loopback instead of asking the container's external DNS resolver.
    rabbit_inetrc = home/"rabbit-inetrc"
    rabbit_aliases = json.dumps(["localhost", socket.gethostname()])
    rabbit_inetrc.write_text(
        '{lookup, [file]}.\n'
        '{host, {127,0,0,1}, ' + rabbit_aliases + '}.\n'
    )
    password = secrets.token_urlsafe(24)
    # BLOB_STORE=local refuses to start unless LOCAL_FILE_STORAGE_PATH is a mounted volume
    # ("File uploads are not set up on this instance"). /tmp is the container's own tmpfs
    # mount; files there last for the session, which is all a disposable chat or Case needs.
    env = dict(os.environ, ENV="selfhost", AUTH_MODE="local", BLOB_STORE="local",
        LOCAL_FILE_STORAGE_PATH="/tmp",
        PYTHONPATH="/app/apps/api:/app/libs",
        MONGO_DB="mongodb://127.0.0.1:27017/gaia", REDIS_URL="redis://127.0.0.1:6379/0",
        CHROMADB_HOST="127.0.0.1", CHROMADB_PORT="8001",
        POSTGRES_URL=f"postgresql://appuser:{password}@127.0.0.1:5432/langgraph",
        RABBITMQ_URL=f"amqp://abb:{password}@127.0.0.1:5672/",
        AGENT_SECRET=secrets.token_urlsafe(32), BOT_SESSION_TOKEN_SECRET=secrets.token_urlsafe(32),
        EMAIL_UNSUBSCRIBE_SECRET=secrets.token_urlsafe(32),
        RABBITMQ_DEFAULT_USER="abb", RABBITMQ_DEFAULT_PASS=password,
        RABBITMQ_MNESIA_BASE=str(home/"rabbit-db"), RABBITMQ_LOG_BASE=str(home/"rabbit-logs"),
        RABBITMQ_NODENAME="rabbit@localhost", RABBITMQ_LOGS="-",
        RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS="+S 2:2 +SDcpu 1 +SDio 1 +A 2",
        GLIBC_TUNABLES="glibc.pthread.rseq=0",
        # The API and worker share the container's memory during local embedding and delegation.
        MEMORY_ONNX_THREADS="1", MEMORY_SIDECAR_MAX_BATCH_TEXTS="2", ARQ_MAX_JOBS="2",
        OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1",
        NUMEXPR_NUM_THREADS="1", RAYON_NUM_THREADS="1", TOKIO_WORKER_THREADS="2")
    # Resolve python and all native subprocesses outside the ABB worker venv.
    env["PATH"] = env.pop("GAIA_NATIVE_PATH", env["PATH"])
    if env.get("ABB_GAIA_TRACE_ENDPOINT") and env.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT") == "true":
        endpoint = env["ABB_GAIA_TRACE_ENDPOINT"]
        env.update(LANGFUSE_PUBLIC_KEY="pk-lf-abb-" + secrets.token_hex(16),
                   LANGFUSE_SECRET_KEY="local-only", LANGFUSE_HOST=endpoint, LANGFUSE_BASE_URL=endpoint,
                   LANGFUSE_OTEL_TRACES_EXPORT_PATH="v1/traces", LANGFUSE_FLUSH_AT="1",
                   LANGFUSE_MEDIA_UPLOAD_ENABLED="false")
    processes = []
    def launch(name, argv, extra=None):
        stream = (home/f"{name}.log").open("w")
        process = subprocess.Popen(argv, cwd="/app/apps/api", env=dict(env, **(extra or {})),
            stdout=stream, stderr=subprocess.STDOUT)
        processes.append(process)
        return process
    def wait_port(port, seconds=120):
        deadline = time.monotonic()+seconds
        while time.monotonic() < deadline:
            if any(process.poll() is not None for process in processes):
                raise startup_error(f"Native service exited while waiting for port {port}", sorted(home.glob("*.log")), env, [password])
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    return
            except OSError:
                time.sleep(1)
        raise startup_error(f"Native infrastructure port {port} did not start", sorted(home.glob("*.log")), env, [password])
    for name in ("mongo", "chroma", "rabbit-db", "rabbit-logs"):
        (home/name).mkdir(exist_ok=True)
    pg = sorted(Path("/usr/lib/postgresql").glob("*/bin"))[-1]
    pw = home/"pg-password"
    pw.write_text(password)
    pw.chmod(0o600)
    subprocess.run([str(pg/"initdb"), "-D", str(home/"pg"), "-U", "appuser",
        "--auth-host=scram-sha-256", "--auth-local=trust", "--pwfile="+str(pw)], check=True,
        stdout=subprocess.DEVNULL)
    launch("postgres", [str(pg/"postgres"), "-D", str(home/"pg"), "-h", "127.0.0.1", "-k", str(home)])
    wait_port(5432)
    subprocess.run([str(pg/"createdb"), "-h", str(home), "-U", "appuser", "langgraph"], check=True)
    launch("redis", ["redis-server", "--bind", "127.0.0.1", "--dir", str(home)])
    launch("mongo", ["mongod", "--bind_ip", "127.0.0.1", "--dbpath", str(home/"mongo")])
    launch("rabbit", ["/usr/sbin/rabbitmq-server"], {"ERL_INETRC": str(rabbit_inetrc)})
    launch("chroma", ["/opt/chroma/bin/chroma", "run", "--host", "127.0.0.1", "--port", "8001", "--path", str(home/"chroma")])
    for port in (6379, 27017, 5672, 8001):
        wait_port(port)
    subprocess.run(["python", "-m", "scripts.migrate_conversations"], cwd="/app/apps/api", env=env,
        check=True, stdout=(home/"migration.log").open("w"), stderr=subprocess.STDOUT)
    infrastructure = processes.copy()
    api = launch("api", ["python", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000"],
        {"WORKER_TYPE": "main_app"})
    # Both processes seed the same local embedding index on startup. Let the API
    # finish first so the worker can reuse its writes after the port is ready.
    wait_port(8000, 600)
    worker = launch("worker", ["python", "-m", "arq", "app.worker.WorkerSettings",
        "--custom-log-dict", "app.workers.config.log_config.ARQ_LOG_CONFIG"],
        {"WORKER_TYPE": "arq_worker", "GAIA_SERVICE_NAME": "arq_worker"})
    return infrastructure, (api, worker)
