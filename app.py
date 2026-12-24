"""
ServerPulse – Server Health Monitoring Dashboard
================================================

A single FastAPI application that:

* simulates a fleet of servers and keeps their metrics in memory,
* updates those metrics gradually in a background task,
* raises (and de-duplicates) alerts when thresholds are breached,
* exposes a JSON REST API under /api, and
* serves the dashboard UI with Jinja2 templates and static files.

No database, no authentication, no external services.
"""

from __future__ import annotations

import asyncio
import ipaddress
import random
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator

# ---------------------------------------------------------------------------
# Application constants
# ---------------------------------------------------------------------------

APP_NAME = "ServerPulse"
APP_VERSION = "1.0.0"
APP_DESCRIPTION = (
    "ServerPulse is a server health monitoring dashboard that tracks CPU, memory, "
    "disk and network utilisation, availability and alerts for a fleet of "
    "simulated servers from one centralised interface."
)

BASE_DIR = Path(__file__).resolve().parent

TICK_SECONDS = 10                    # how often live metrics are updated
HISTORY_SECONDS = 24 * 60 * 60       # how much history is kept in memory
HISTORY_POINTS = HISTORY_SECONDS // TICK_SECONDS
MAX_CHART_POINTS = 120               # history responses are down-sampled to this

RANGE_SECONDS = {"15m": 15 * 60, "1h": 60 * 60, "6h": 6 * 60 * 60, "24h": 24 * 60 * 60}

# Threshold rules: (warning_from, critical_above). Values follow the product spec.
THRESHOLDS = {
    "cpu": (70.0, 85.0),
    "memory": (75.0, 90.0),
    "disk": (80.0, 90.0),
}
HYSTERESIS = 3.0  # a metric must fall this far below a threshold to be considered recovered

METRIC_LABELS = {"cpu": "CPU", "memory": "Memory", "disk": "Disk"}
LEVEL_RANK = {"normal": 0, "warning": 1, "critical": 2}

OPERATING_SYSTEMS = [
    "Ubuntu 24.04 LTS",
    "Ubuntu 22.04 LTS",
    "Amazon Linux 2023",
    "Red Hat Enterprise Linux 9",
    "Debian 12",
    "Windows Server 2022",
]

# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def iso(ts: float) -> str:
    """Epoch seconds -> ISO-8601 UTC string."""
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def metric_level(metric: str, value: Optional[float]) -> str:
    """Status label for a single value: normal / warning / critical."""
    if value is None:
        return "normal"
    warning_from, critical_above = THRESHOLDS[metric]
    if value > critical_above:
        return "critical"
    if value >= warning_from:
        return "warning"
    return "normal"


def level_with_hysteresis(metric: str, value: float, previous: str) -> str:
    """Like metric_level, but only steps down once the value clears the threshold by HYSTERESIS.

    This stops a value hovering around a threshold from flapping between levels.
    """
    raw = metric_level(metric, value)
    if LEVEL_RANK[raw] >= LEVEL_RANK[previous]:
        return raw
    warning_from, critical_above = THRESHOLDS[metric]
    if previous == "critical" and value > critical_above - HYSTERESIS:
        return "critical"
    if previous in ("critical", "warning") and value >= warning_from - HYSTERESIS:
        return "warning"
    return raw


def health_of(server: dict) -> str:
    """Overall health label of a server: healthy / warning / critical / offline."""
    if server["status"] == "offline":
        return "offline"
    levels = [metric_level(m, server[m]) for m in ("cpu", "memory", "disk")]
    if "critical" in levels:
        return "critical"
    if "warning" in levels:
        return "warning"
    return "healthy"


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class ServerCreate(BaseModel):
    name: str = Field(..., min_length=3, max_length=40)
    ip_address: str
    operating_system: str = Field(..., min_length=2, max_length=60)
    location: str = Field(..., min_length=2, max_length=60)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        value = value.strip()
        allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")
        if len(value) < 3:
            raise ValueError("Server name must be at least 3 characters long")
        if not set(value) <= allowed:
            raise ValueError("Server name may only contain letters, numbers, '-', '_' and '.'")
        return value

    @field_validator("ip_address")
    @classmethod
    def validate_ip(cls, value: str) -> str:
        value = value.strip()
        try:
            return str(ipaddress.IPv4Address(value))
        except ValueError:
            raise ValueError("Enter a valid IPv4 address, for example 10.0.1.25") from None

    @field_validator("operating_system", "location")
    @classmethod
    def strip_text(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("This field is required")
        return value


class Server(BaseModel):
    id: str
    name: str
    ip_address: str
    operating_system: str
    location: str
    status: Literal["online", "offline"]
    health: Literal["healthy", "warning", "critical", "offline"]
    cpu: Optional[float]
    memory: Optional[float]
    disk: Optional[float]
    network_upload: float
    network_download: float
    last_heartbeat: str
    uptime_seconds: Optional[int]


class ActivityEvent(BaseModel):
    timestamp: str
    type: Literal["status", "warning", "critical", "recovery", "info"]
    message: str


class ServerDetail(Server):
    activity: list[ActivityEvent]


class Alert(BaseModel):
    id: str
    title: str
    server_id: str
    server_name: str
    severity: Literal["critical", "warning", "info"]
    description: str
    timestamp: str
    resolved: bool
    resolved_at: Optional[str]
    metric: str


class Settings(BaseModel):
    auto_refresh: bool = True
    refresh_interval: Literal[10, 15, 30, 60, 120] = 30
    default_view: Literal["overview", "servers", "performance", "alerts"] = "overview"


class MetricPoint(BaseModel):
    timestamp: str
    cpu: Optional[float]
    memory: Optional[float]
    disk: Optional[float]
    network_upload: Optional[float]
    network_download: Optional[float]


class MetricHistory(BaseModel):
    scope: str
    range: str
    interval_seconds: int
    points: list[MetricPoint]


# ---------------------------------------------------------------------------
# Simulation profiles for the initial fleet
#
# Each metric has a target value the simulated value drifts towards. "changes"
# moves those targets at a point in the past, so the 24-hour history shows how
# each condition developed (for example the API server's CPU ramping up).
# ---------------------------------------------------------------------------

INITIAL_SERVERS = [
    {   # Healthy server
        "name": "Production-Web-01", "ip": "10.0.1.11", "os": "Ubuntu 24.04 LTS",
        "location": "Mumbai (ap-south-1)",
        "targets": {"cpu": 34, "memory": 52, "disk": 46, "up": 85, "down": 210},
        "changes": [],
        "offline_minutes_ago": None,
    },
    {   # High CPU server
        "name": "Production-API-01", "ip": "10.0.1.24", "os": "Amazon Linux 2023",
        "location": "Mumbai (ap-south-1)",
        "targets": {"cpu": 48, "memory": 66, "disk": 58, "up": 140, "down": 160},
        "changes": [(130, {"cpu": 91, "memory": 79})],
        "offline_minutes_ago": None,
    },
    {   # High memory server
        "name": "Database-Server-01", "ip": "10.0.2.15", "os": "Red Hat Enterprise Linux 9",
        "location": "Singapore (ap-southeast-1)",
        "targets": {"cpu": 52, "memory": 81, "disk": 79, "up": 60, "down": 95},
        "changes": [(310, {"memory": 93.5, "disk": 84})],
        "offline_minutes_ago": None,
    },
    {   # High disk usage server
        "name": "Staging-Server-01", "ip": "10.0.3.31", "os": "Debian 12",
        "location": "Frankfurt (eu-central-1)",
        "targets": {"cpu": 26, "memory": 44, "disk": 86, "up": 22, "down": 40},
        "changes": [(540, {"disk": 94.5})],
        "offline_minutes_ago": None,
    },
    {   # Offline server
        "name": "Development-Server-01", "ip": "10.0.4.42", "os": "Ubuntu 22.04 LTS",
        "location": "N. Virginia (us-east-1)",
        "targets": {"cpu": 22, "memory": 38, "disk": 41, "up": 12, "down": 18},
        "changes": [],
        "offline_minutes_ago": 27,
    },
]

# Random-walk behaviour per metric: (mean reversion per tick, noise)
DYNAMICS = {
    "cpu": (0.15, 1.5),
    "memory": (0.05, 0.6),
    "disk": (0.02, 0.04),
    "up": (0.2, 0.08),     # noise for network is relative (8 % of target)
    "down": (0.2, 0.08),
}


# ---------------------------------------------------------------------------
# In-memory monitoring state
# ---------------------------------------------------------------------------


class MonitoringState:
    """Holds servers, history, alerts and settings, and advances the simulation.

    Every method runs on the asyncio event loop (the API handlers are async and
    the simulator is an asyncio task), so no locking is required.
    """

    def __init__(self) -> None:
        self.started_at = time.time()
        self.servers: dict[str, dict] = {}
        self.history: dict[str, deque] = {}       # server_id -> deque of point tuples
        self.ticks: deque = deque(maxlen=HISTORY_POINTS)  # timestamps shared by all servers
        self.alerts: list[dict] = []
        self.activity: dict[str, deque] = {}
        self.levels: dict[tuple[str, str], str] = {}  # (server_id, metric) -> current level
        self.settings = Settings()
        self._server_seq = 0
        self._alert_seq = 1000
        self.last_tick = 0.0

    # -- identifiers -----------------------------------------------------------------

    def _next_server_id(self) -> str:
        self._server_seq += 1
        return f"srv-{self._server_seq:03d}"

    def _next_alert_id(self) -> str:
        self._alert_seq += 1
        return f"ALT-{self._alert_seq}"

    # -- server creation -------------------------------------------------------------

    def _new_server(self, name: str, ip: str, os_name: str, location: str,
                    targets: dict, created_at: float) -> dict:
        server_id = self._next_server_id()
        server = {
            "id": server_id,
            "name": name,
            "ip_address": ip,
            "operating_system": os_name,
            "location": location,
            "status": "online",
            "targets": dict(targets),
            "cpu": round(float(targets["cpu"]), 1),
            "memory": round(float(targets["memory"]), 1),
            "disk": round(float(targets["disk"]), 1),
            "network_upload": round(float(targets["up"]), 1),
            "network_download": round(float(targets["down"]), 1),
            "last_heartbeat": created_at,
            "online_since": created_at,
            "created_at": created_at,
        }
        self.servers[server_id] = server
        self.history[server_id] = deque(maxlen=HISTORY_POINTS)
        self.activity[server_id] = deque(maxlen=60)
        for metric in THRESHOLDS:
            self.levels[(server_id, metric)] = "normal"
        return server

    def bootstrap(self) -> None:
        """Create the initial fleet and back-fill 24 hours of history."""
        now = time.time()
        start = now - HISTORY_SECONDS
        plans = []
        for spec in INITIAL_SERVERS:
            server = self._new_server(spec["name"], spec["ip"], spec["os"], spec["location"],
                                      spec["targets"], start)
            self._log(server["id"], "info", "Monitoring agent connected", start)
            changes = [(now - minutes * 60, targets) for minutes, targets in spec["changes"]]
            offline_at = (now - spec["offline_minutes_ago"] * 60
                          if spec["offline_minutes_ago"] is not None else None)
            plans.append((server, changes, offline_at))

        tick = start
        while tick <= now:
            for server, changes, offline_at in plans:
                for change_at, targets in changes:
                    if change_at <= tick < change_at + TICK_SECONDS:
                        server["targets"].update(targets)
                if offline_at is not None and server["status"] == "online" and tick >= offline_at:
                    self._set_offline(server, tick, reason="Heartbeat lost: no response from monitoring agent")
            self._advance(tick)
            tick += TICK_SECONDS

        self._seed_past_incidents(now)

    def _seed_past_incidents(self, now: float) -> None:
        """A few historical, already-resolved alerts so the alert history is not empty."""
        past = [
            ("Production-Web-01", "cpu", "warning", "High CPU Usage",
             "CPU utilization reached 78.4% during a traffic spike.", 19 * 3600, 18.5 * 3600),
            ("Database-Server-01", "info", "info", "Scheduled Backup Completed",
             "Nightly database backup completed successfully in 14 minutes.", 15 * 3600, 14.9 * 3600),
            ("Staging-Server-01", "memory", "warning", "Elevated Memory Usage",
             "Memory utilization reached 77.2% during an integration test run.", 11 * 3600, 10.6 * 3600),
            ("Production-API-01", "info", "info", "Deployment Completed",
             "Application release deployed and health checks passed.", 6 * 3600, 5.9 * 3600),
        ]
        by_name = {s["name"]: s for s in self.servers.values()}
        for name, metric, severity, title, description, ago, resolved_ago in past:
            server = by_name[name]
            alert = self._create_alert(server, metric, severity, title, description, now - ago)
            alert["resolved"] = True
            alert["resolved_at"] = now - resolved_ago
        self.alerts.sort(key=lambda a: a["timestamp"])

    def add_server(self, payload: ServerCreate) -> dict:
        names = {s["name"].lower() for s in self.servers.values()}
        if payload.name.lower() in names:
            raise HTTPException(status.HTTP_409_CONFLICT, f"A server named '{payload.name}' already exists")
        ips = {s["ip_address"] for s in self.servers.values()}
        if payload.ip_address in ips:
            raise HTTPException(status.HTTP_409_CONFLICT, f"IP address {payload.ip_address} is already registered")

        now = time.time()
        targets = {
            "cpu": random.uniform(18, 45),
            "memory": random.uniform(30, 60),
            "disk": random.uniform(25, 60),
            "up": random.uniform(15, 90),
            "down": random.uniform(25, 150),
        }
        server = self._new_server(payload.name, payload.ip_address, payload.operating_system,
                                  payload.location, targets, now)
        self._log(server["id"], "info", "Server registered and monitoring agent connected", now)
        self._create_alert(server, "info", "info", "New Server Registered",
                           f"{server['name']} ({server['ip_address']}) was added to monitoring.", now)
        # Start its history with the current values so charts have a first point.
        self._record_point(server)
        return server

    # -- simulation --------------------------------------------------------------------

    def tick(self) -> None:
        self._advance(time.time())

    def _advance(self, now: float) -> None:
        self.ticks.append(now)
        for server in self.servers.values():
            if server["status"] == "online":
                self._step_metrics(server)
                server["last_heartbeat"] = now
                self._evaluate_thresholds(server, now)
            self._record_point(server)
        self.last_tick = now

    @staticmethod
    def _walk(current: float, target: float, reversion: float, noise: float) -> float:
        return current + (target - current) * reversion + random.gauss(0, noise)

    def _step_metrics(self, server: dict) -> None:
        targets = server["targets"]
        for metric in ("cpu", "memory", "disk"):
            reversion, noise = DYNAMICS[metric]
            server[metric] = round(clamp(self._walk(server[metric], targets[metric], reversion, noise), 0.5, 99.5), 1)
        for key, target_key in (("network_upload", "up"), ("network_download", "down")):
            reversion, noise = DYNAMICS[target_key]
            target = targets[target_key]
            server[key] = round(max(0.0, self._walk(server[key], target, reversion, noise * target)), 1)

    def _record_point(self, server: dict) -> None:
        online = server["status"] == "online"
        self.history[server["id"]].append((
            server["cpu"] if online else None,
            server["memory"] if online else None,
            server["disk"] if online else None,
            server["network_upload"] if online else None,
            server["network_download"] if online else None,
        ))

    def _set_offline(self, server: dict, when: float, reason: str) -> None:
        server["status"] = "offline"
        server["online_since"] = None
        server["network_upload"] = 0.0
        server["network_download"] = 0.0
        self._log(server["id"], "status", "Status changed: Online → Offline", when)
        self._log(server["id"], "critical", reason, when)
        if not self._open_alert(server["id"], "availability"):
            self._create_alert(server, "availability", "critical", "Server Offline",
                               f"{server['name']} stopped sending heartbeats and is unreachable. {reason}.", when)

    # -- alerts ------------------------------------------------------------------------

    def _open_alert(self, server_id: str, metric: str) -> Optional[dict]:
        for alert in reversed(self.alerts):
            if alert["server_id"] == server_id and alert["metric"] == metric and not alert["resolved"]:
                return alert
        return None

    def _create_alert(self, server: dict, metric: str, severity: str, title: str,
                      description: str, when: float) -> dict:
        alert = {
            "id": self._next_alert_id(),
            "title": title,
            "server_id": server["id"],
            "server_name": server["name"],
            "severity": severity,
            "description": description,
            "timestamp": when,
            "resolved": False,
            "resolved_at": None,
            "metric": metric,
        }
        self.alerts.append(alert)
        return alert

    def _evaluate_thresholds(self, server: dict, now: float) -> None:
        """Raise alerts when a metric enters a worse level.

        An alert is only raised on the transition into warning/critical, and never
        while an unresolved alert for the same server and metric already exists, so
        a sustained condition produces exactly one alert.
        """
        for metric in ("cpu", "memory", "disk"):
            key = (server["id"], metric)
            previous = self.levels[key]
            value = server[metric]
            level = level_with_hysteresis(metric, value, previous)
            if level == previous:
                continue
            self.levels[key] = level
            label = METRIC_LABELS[metric]

            if LEVEL_RANK[level] < LEVEL_RANK[previous]:
                if level == "normal":
                    self._log(server["id"], "recovery", f"{label} utilization back to normal ({value:.1f}%)", now)
                else:
                    self._log(server["id"], "recovery", f"{label} utilization eased to warning level ({value:.1f}%)", now)
                continue

            warning_from, critical_above = THRESHOLDS[metric]
            if level == "critical":
                title = f"Critical {label} Usage"
                description = (f"{label} utilization on {server['name']} is {value:.1f}%, "
                               f"above the critical threshold of {critical_above:.0f}%.")
            else:
                title = f"High {label} Usage"
                description = (f"{label} utilization on {server['name']} is {value:.1f}%, "
                               f"above the warning threshold of {warning_from:.0f}%.")
            self._log(server["id"], level, description, now)

            existing = self._open_alert(server["id"], metric)
            if existing:
                # Escalate the existing open alert instead of creating a duplicate.
                if LEVEL_RANK[level] > LEVEL_RANK.get(existing["severity"], 0):
                    existing.update(severity=level, title=title, description=description, timestamp=now)
            else:
                self._create_alert(server, metric, level, title, description, now)

    def resolve_alert(self, alert_id: str) -> dict:
        for alert in self.alerts:
            if alert["id"] == alert_id:
                if alert["resolved"]:
                    raise HTTPException(status.HTTP_409_CONFLICT, f"Alert {alert_id} is already resolved")
                alert["resolved"] = True
                alert["resolved_at"] = time.time()
                self._log(alert["server_id"], "info", f"Alert {alert_id} ({alert['title']}) marked as resolved",
                          alert["resolved_at"])
                return alert
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Alert {alert_id} not found")

    # -- activity log --------------------------------------------------------------------

    def _log(self, server_id: str, kind: str, message: str, when: float) -> None:
        self.activity[server_id].append({"timestamp": when, "type": kind, "message": message})

    # -- read models -----------------------------------------------------------------------

    def get_server(self, server_id: str) -> dict:
        server = self.servers.get(server_id)
        if not server:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"Server {server_id} not found")
        return server

    def server_out(self, server: dict) -> dict:
        online = server["status"] == "online"
        return {
            "id": server["id"],
            "name": server["name"],
            "ip_address": server["ip_address"],
            "operating_system": server["operating_system"],
            "location": server["location"],
            "status": server["status"],
            "health": health_of(server),
            "cpu": server["cpu"] if online else None,
            "memory": server["memory"] if online else None,
            "disk": server["disk"] if online else None,
            "network_upload": server["network_upload"] if online else 0.0,
            "network_download": server["network_download"] if online else 0.0,
            "last_heartbeat": iso(server["last_heartbeat"]),
            "uptime_seconds": int(time.time() - server["online_since"]) if online and server["online_since"] else None,
        }

    def alert_out(self, alert: dict) -> dict:
        out = dict(alert)
        out["timestamp"] = iso(alert["timestamp"])
        out["resolved_at"] = iso(alert["resolved_at"]) if alert["resolved_at"] else None
        return out

    def history_for(self, server_ids: list[str], range_key: str, aggregate: bool) -> dict:
        """Down-sampled history for one server or the whole fleet.

        Every server appends one point per tick, so a server's history lines up with
        the most recent len(history) entries of the shared tick list.
        """
        ticks = list(self.ticks)
        total = len(ticks)
        window = RANGE_SECONDS[range_key] // TICK_SECONDS
        start_index = max(0, total - window)
        bucket = max(1, (total - start_index + MAX_CHART_POINTS - 1) // MAX_CHART_POINTS)

        series = []
        for sid in server_ids:
            points = list(self.history[sid])
            series.append((total - len(points), points))  # (offset into ticks, points)

        out_points = []
        for b_start in range(start_index, total, bucket):
            b_end = min(total, b_start + bucket)
            sums = {"cpu": [], "memory": [], "disk": [], "up": [], "down": []}
            for i in range(b_start, b_end):
                tick_cpu, tick_mem, tick_disk, tick_up, tick_down = [], [], [], [], []
                for offset, points in series:
                    j = i - offset
                    if j < 0:
                        continue
                    cpu, mem, disk, up, down = points[j]
                    if cpu is None:
                        continue
                    tick_cpu.append(cpu)
                    tick_mem.append(mem)
                    tick_disk.append(disk)
                    tick_up.append(up)
                    tick_down.append(down)
                if not tick_cpu:
                    continue
                # Fleet view: average utilisation, total network traffic.
                sums["cpu"].append(sum(tick_cpu) / len(tick_cpu))
                sums["memory"].append(sum(tick_mem) / len(tick_mem))
                sums["disk"].append(sum(tick_disk) / len(tick_disk))
                sums["up"].append(sum(tick_up) if aggregate else tick_up[0])
                sums["down"].append(sum(tick_down) if aggregate else tick_down[0])

            def avg(values: list[float]) -> Optional[float]:
                return round(sum(values) / len(values), 1) if values else None

            out_points.append({
                "timestamp": iso(ticks[b_end - 1]),
                "cpu": avg(sums["cpu"]),
                "memory": avg(sums["memory"]),
                "disk": avg(sums["disk"]),
                "network_upload": avg(sums["up"]),
                "network_download": avg(sums["down"]),
            })

        return {
            "range": range_key,
            "interval_seconds": bucket * TICK_SECONDS,
            "points": out_points,
        }


state = MonitoringState()


async def simulator() -> None:
    """Background task: advance the simulation every TICK_SECONDS."""
    while True:
        await asyncio.sleep(TICK_SECONDS)
        try:
            state.tick()
        except Exception as exc:  # keep the simulator alive whatever happens
            print(f"[serverpulse] simulator error: {exc!r}")


@asynccontextmanager
async def lifespan(_: FastAPI):
    state.bootstrap()
    task = asyncio.create_task(simulator())
    try:
        yield
    finally:
        task.cancel()


# ---------------------------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------------------------

app = FastAPI(
    title=f"{APP_NAME} API",
    version=APP_VERSION,
    description="REST API for the ServerPulse server health monitoring dashboard.",
    lifespan=lifespan,
)

app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")


@app.exception_handler(Exception)
async def unhandled_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    print(f"[serverpulse] unhandled error: {exc!r}")
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


# -- UI --------------------------------------------------------------------------------

@app.get("/", include_in_schema=False)
async def index(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        {"app_name": APP_NAME, "app_version": APP_VERSION, "operating_systems": OPERATING_SYSTEMS},
    )


# -- API -------------------------------------------------------------------------------

@app.get("/api/health", tags=["System"])
async def health():
    return {
        "status": "healthy",
        "application": APP_NAME,
        "version": APP_VERSION,
        "description": APP_DESCRIPTION,
        "uptime_seconds": int(time.time() - state.started_at),
        "last_metrics_update": iso(state.last_tick) if state.last_tick else None,
        "monitored_servers": len(state.servers),
        "timestamp": iso(time.time()),
    }


@app.get("/api/overview", tags=["Overview"])
async def overview():
    servers = list(state.servers.values())
    online = [s for s in servers if s["status"] == "online"]
    active_alerts = [a for a in state.alerts if not a["resolved"]]

    def resource(metric: str) -> dict:
        values = [(s[metric], s) for s in online]
        if not values:
            return {"value": None, "status": "normal", "peak_value": None, "peak_server": None}
        average = round(sum(v for v, _ in values) / len(values), 1)
        peak_value, peak_server = max(values, key=lambda item: item[0])
        return {
            "value": average,
            "status": metric_level(metric, average),
            "peak_value": peak_value,
            "peak_server": peak_server["name"],
            "peak_status": metric_level(metric, peak_value),
        }

    return {
        "total_servers": len(servers),
        "online_servers": len(online),
        "offline_servers": len(servers) - len(online),
        "availability_percent": round(len(online) / len(servers) * 100, 1) if servers else 0.0,
        "active_alerts": len(active_alerts),
        "critical_alerts": sum(1 for a in active_alerts if a["severity"] == "critical"),
        "warning_alerts": sum(1 for a in active_alerts if a["severity"] == "warning"),
        "health_breakdown": {
            label: sum(1 for s in servers if health_of(s) == label)
            for label in ("healthy", "warning", "critical", "offline")
        },
        "resources": {
            "cpu": resource("cpu"),
            "memory": resource("memory"),
            "disk": resource("disk"),
        },
        "network": {
            "upload": round(sum(s["network_upload"] for s in online), 1),
            "download": round(sum(s["network_download"] for s in online), 1),
            "unit": "Mbps",
        },
        "thresholds": {m: {"warning": w, "critical": c} for m, (w, c) in THRESHOLDS.items()},
        "generated_at": iso(time.time()),
    }


@app.get("/api/servers", response_model=list[Server], tags=["Servers"])
async def list_servers():
    return [state.server_out(s) for s in state.servers.values()]


@app.post("/api/servers", response_model=Server, status_code=status.HTTP_201_CREATED, tags=["Servers"])
async def create_server(payload: ServerCreate):
    return state.server_out(state.add_server(payload))


@app.get("/api/servers/{server_id}", response_model=ServerDetail, tags=["Servers"])
async def get_server(server_id: str):
    server = state.get_server(server_id)
    out = state.server_out(server)
    out["activity"] = [
        {"timestamp": iso(e["timestamp"]), "type": e["type"], "message": e["message"]}
        for e in reversed(state.activity[server_id])
    ]
    return out


@app.get("/api/servers/{server_id}/metrics", response_model=MetricHistory, tags=["Metrics"])
async def server_metrics(server_id: str, range: Literal["15m", "1h", "6h", "24h"] = Query("1h")):
    state.get_server(server_id)
    return {"scope": server_id, **state.history_for([server_id], range, aggregate=False)}


@app.get("/api/metrics/history", response_model=MetricHistory, tags=["Metrics"])
async def metrics_history(range: Literal["15m", "1h", "6h", "24h"] = Query("1h")):
    return {"scope": "all", **state.history_for(list(state.servers), range, aggregate=True)}


@app.get("/api/alerts", response_model=list[Alert], tags=["Alerts"])
async def list_alerts(
    severity: Optional[Literal["critical", "warning", "info"]] = None,
    alert_status: Optional[Literal["active", "resolved"]] = Query(None, alias="status"),
    server_id: Optional[str] = None,
    limit: Optional[int] = Query(None, ge=1, le=500),
):
    alerts = sorted(state.alerts, key=lambda a: a["timestamp"], reverse=True)
    if severity:
        alerts = [a for a in alerts if a["severity"] == severity]
    if alert_status:
        alerts = [a for a in alerts if a["resolved"] == (alert_status == "resolved")]
    if server_id:
        alerts = [a for a in alerts if a["server_id"] == server_id]
    if limit:
        alerts = alerts[:limit]
    return [state.alert_out(a) for a in alerts]


@app.patch("/api/alerts/{alert_id}/resolve", response_model=Alert, tags=["Alerts"])
async def resolve_alert(alert_id: str):
    return state.alert_out(state.resolve_alert(alert_id))


@app.get("/api/settings", response_model=Settings, tags=["Settings"])
async def get_settings():
    return state.settings


@app.put("/api/settings", response_model=Settings, tags=["Settings"])
async def update_settings(payload: Settings):
    state.settings = payload
    return state.settings


# ---------------------------------------------------------------------------
# Run directly with:  python app.py
# (equivalent to:     uvicorn app:app --host 0.0.0.0 --port 8000)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
