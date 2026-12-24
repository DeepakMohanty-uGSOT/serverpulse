"""
ServerPulse – Server Health Monitoring Dashboard
================================================

A single FastAPI application that:

* reads real CPU, memory, disk, network and uptime figures from the machine it
  runs on (for example your EC2 instance) every 10 seconds,
* keeps those readings in memory as history for the charts,
* raises (and de-duplicates) alerts when thresholds are breached,
* exposes a JSON REST API under /api, and
* serves the dashboard UI with Jinja2 templates and static files.

No database and no authentication.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import platform
import re
import socket
import time
import urllib.request
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

import psutil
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
    "disk and network utilisation, availability and alerts of the machine it "
    "runs on, using real readings from the operating system."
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
# Real host metrics
#
# Everything below is read from the machine ServerPulse runs on (your EC2
# instance): the same kernel counters that `top`, `free -m`, `df -h`,
# `cat /proc/net/dev` and `uptime` show in a terminal, read through psutil.
# Instance details (ID, IP, Availability Zone) come from the EC2 instance
# metadata service at 169.254.169.254.
# ---------------------------------------------------------------------------

IMDS_URL = "http://169.254.169.254/latest"

REGION_NAMES = {
    "us-east-1": "N. Virginia", "us-east-2": "Ohio", "us-west-1": "N. California",
    "us-west-2": "Oregon", "ca-central-1": "Canada Central", "sa-east-1": "São Paulo",
    "eu-west-1": "Ireland", "eu-west-2": "London", "eu-west-3": "Paris",
    "eu-central-1": "Frankfurt", "eu-central-2": "Zurich", "eu-north-1": "Stockholm",
    "eu-south-1": "Milan", "ap-south-1": "Mumbai", "ap-south-2": "Hyderabad",
    "ap-southeast-1": "Singapore", "ap-southeast-2": "Sydney", "ap-southeast-3": "Jakarta",
    "ap-northeast-1": "Tokyo", "ap-northeast-2": "Seoul", "ap-northeast-3": "Osaka",
    "ap-east-1": "Hong Kong", "me-south-1": "Bahrain", "me-central-1": "UAE",
    "af-south-1": "Cape Town",
}

# Virtual interfaces are skipped so traffic is not counted twice (loopback,
# the Docker bridge and the per-container veth pairs).
SKIP_INTERFACE_PREFIXES = ("lo", "docker", "veth", "br-", "virbr", "cni", "flannel", "utun", "awdl", "llw", "gif", "stf", "anpi", "bridge", "ap")


def _imds_get(path: str, token: Optional[str]) -> Optional[str]:
    headers = {"X-aws-ec2-metadata-token": token} if token else {}
    try:
        req = urllib.request.Request(f"{IMDS_URL}/{path}", headers=headers)
        with urllib.request.urlopen(req, timeout=1) as resp:
            return resp.read().decode().strip() or None
    except Exception:
        return None


def read_instance_identity() -> dict:
    """Name, IP, OS and location of this machine, from EC2 metadata when available."""
    token = None
    try:  # IMDSv2 session token (falls back to IMDSv1 if this fails)
        req = urllib.request.Request(f"{IMDS_URL}/api/token", method="PUT",
                                     headers={"X-aws-ec2-metadata-token-ttl-seconds": "21600"})
        with urllib.request.urlopen(req, timeout=1) as resp:
            token = resp.read().decode().strip()
    except Exception:
        pass

    instance_id = _imds_get("meta-data/instance-id", token)
    on_ec2 = instance_id is not None

    name = os.environ.get("SERVER_NAME")
    if not name and on_ec2:
        name = _imds_get("meta-data/tags/instance/Name", token)  # needs "tags in metadata" enabled
    if not name and on_ec2:
        # The instance's own host name (inside Docker, gethostname() is the container ID).
        hostname = _imds_get("meta-data/local-hostname", token)
        name = hostname.split(".")[0] if hostname else None
    if not name:
        name = socket.gethostname().split(".")[0]

    ip_address = None
    if on_ec2:
        ip_address = _imds_get("meta-data/public-ipv4", token) or _imds_get("meta-data/local-ipv4", token)
    if not ip_address:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))  # no packet is sent; only picks the outbound interface
                ip_address = s.getsockname()[0]
        except OSError:
            ip_address = "127.0.0.1"

    if on_ec2:
        zone = _imds_get("meta-data/placement/availability-zone", token) or ""
        region = _imds_get("meta-data/placement/region", token) or zone[:-1]
        location = f"{REGION_NAMES.get(region, region)} ({zone or region})"
    else:
        location = "Local machine"

    return {
        "id": instance_id or "srv-001",
        "name": name,
        "ip_address": ip_address,
        "operating_system": read_os_name(),
        "location": location,
        "instance_type": _imds_get("meta-data/instance-type", token) if on_ec2 else None,
    }


def _pretty_name(path: str) -> Optional[str]:
    try:
        for line in Path(path).read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return None


def os_from_kernel() -> Optional[str]:
    """Host distribution worked out from the kernel build string in /proc/version.

    A container shares the host's kernel, so this names the EC2 instance's OS
    (for example Amazon Linux 2023), not the container image's Debian.
    """
    try:
        version = Path("/proc/version").read_text()
    except OSError:
        return None
    release = platform.release()
    if "amzn2023" in version:
        return "Amazon Linux 2023"
    if "amzn2" in version:
        return "Amazon Linux 2"
    match = re.search(r"\.el(\d+)", release)
    if match:
        return f"Red Hat Enterprise Linux {match.group(1)}"
    if "Ubuntu" in version or "ubuntu" in version:
        match = re.search(r"~(\d{2}\.\d{2})", version)  # e.g. "#14~24.04.1-Ubuntu"
        if not match:
            match = re.search(r"ubuntu\d*~(\d{2}\.\d{2})", version)
        if not match:  # compiler version in the build string tells the release
            gcc = re.search(r"\(Ubuntu (\d+)\.", version)
            releases = {"9": "Ubuntu 20.04 LTS", "11": "Ubuntu 22.04 LTS", "12": "Ubuntu 22.04 LTS",
                        "13": "Ubuntu 24.04 LTS", "14": "Ubuntu 24.10"}
            return releases.get(gcc.group(1), "Ubuntu") if gcc else "Ubuntu"
        number = match.group(1)
        lts = number.endswith(".04") and int(number[:2]) % 2 == 0
        return f"Ubuntu {number}{' LTS' if lts else ''}"
    if "Debian" in version or "debian" in version:
        major = ".".join(release.split(".")[:2])
        debian = {"6.12": "13", "6.1": "12", "5.10": "11", "4.19": "10"}
        return f"Debian {debian[major]}" if major in debian else "Debian"
    return f"Linux {release.split('-')[0]}"


def running_in_container() -> bool:
    return Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()


def read_os_name() -> str:
    """The host's operating system name."""
    if platform.system() == "Darwin":
        return f"macOS {platform.mac_ver()[0]}"
    if running_in_container():
        # The container's own /etc/os-release describes the image, not the host.
        return _pretty_name("/host/etc/os-release") or os_from_kernel() or _pretty_name("/etc/os-release") or "Linux"
    return _pretty_name("/etc/os-release") or os_from_kernel() or f"{platform.system()} {platform.release()}"


def disk_path() -> str:
    if os.environ.get("DISK_PATH"):
        return os.environ["DISK_PATH"]
    if platform.system() == "Darwin" and Path("/System/Volumes/Data").exists():
        return "/System/Volumes/Data"  # the macOS volume that actually holds user data
    return "/"


class HostCollector:
    """Takes one reading of CPU, memory, disk and network usage per call."""

    def __init__(self) -> None:
        self.disk_path = disk_path()
        self._net_prev: Optional[tuple[float, int, int]] = None

    def _net_bytes(self) -> tuple[int, int]:
        sent = recv = 0
        for nic, c in psutil.net_io_counters(pernic=True).items():
            if nic.startswith(SKIP_INTERFACE_PREFIXES):
                continue
            sent += c.bytes_sent
            recv += c.bytes_recv
        return sent, recv

    def prime(self) -> None:
        """First call for CPU and network only sets a baseline, so take it once at startup."""
        psutil.cpu_percent(interval=None)
        sent, recv = self._net_bytes()
        self._net_prev = (time.time(), sent, recv)

    def sample(self) -> dict:
        now = time.time()
        sent, recv = self._net_bytes()
        upload = download = 0.0
        if self._net_prev:
            t0, s0, r0 = self._net_prev
            elapsed = max(now - t0, 1e-6)
            upload = max(0, sent - s0) * 8 / elapsed / 1_000_000      # bytes -> megabits per second
            download = max(0, recv - r0) * 8 / elapsed / 1_000_000
        self._net_prev = (now, sent, recv)
        return {
            "cpu": round(psutil.cpu_percent(interval=None), 1),       # % since the previous reading
            "memory": round(psutil.virtual_memory().percent, 1),      # (total - available) / total
            "disk": round(psutil.disk_usage(self.disk_path).percent, 1),
            "network_upload": round(upload, 2),
            "network_download": round(download, 2),
        }


# ---------------------------------------------------------------------------
# In-memory monitoring state
# ---------------------------------------------------------------------------


class MonitoringState:
    """Holds servers, history, alerts and settings, and records real readings.

    Every method runs on the asyncio event loop (the API handlers are async and
    the collector is an asyncio task), so no locking is required.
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
        self.collector = HostCollector()
        self.local_id: Optional[str] = None       # id of the machine this app runs on
        self._server_seq = 1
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

    def _new_server(self, server_id: str, name: str, ip: str, os_name: str, location: str,
                    online: bool, created_at: float) -> dict:
        server = {
            "id": server_id,
            "name": name,
            "ip_address": ip,
            "operating_system": os_name,
            "location": location,
            "status": "online" if online else "offline",
            "cpu": None,
            "memory": None,
            "disk": None,
            "network_upload": 0.0,
            "network_download": 0.0,
            "last_heartbeat": created_at,
            "online_since": None,
            "created_at": created_at,
        }
        self.servers[server_id] = server
        self.history[server_id] = deque(maxlen=HISTORY_POINTS)
        self.activity[server_id] = deque(maxlen=60)
        for metric in THRESHOLDS:
            self.levels[(server_id, metric)] = "normal"
        return server

    def bootstrap(self) -> None:
        """Register this machine and take its first real reading.

        Blocking (metadata lookups and a one-second CPU baseline), so it is run in a
        worker thread at startup. History starts now: nothing is back-filled.
        """
        identity = read_instance_identity()
        self.collector.prime()
        time.sleep(1)
        now = time.time()
        server = self._new_server(identity["id"], identity["name"], identity["ip_address"],
                                  identity["operating_system"], identity["location"], True, now)
        server["online_since"] = psutil.boot_time()  # real system uptime
        self.local_id = server["id"]
        details = f" ({identity['instance_type']})" if identity["instance_type"] else ""
        self._log(server["id"], "info", f"Monitoring agent started on {server['name']}{details}", now)
        self._advance(now)

    def add_server(self, payload: ServerCreate) -> dict:
        names = {s["name"].lower() for s in self.servers.values()}
        if payload.name.lower() in names:
            raise HTTPException(status.HTTP_409_CONFLICT, f"A server named '{payload.name}' already exists")
        ips = {s["ip_address"] for s in self.servers.values()}
        if payload.ip_address in ips:
            raise HTTPException(status.HTTP_409_CONFLICT, f"IP address {payload.ip_address} is already registered")

        # ServerPulse only measures the machine it runs on, so a registered server
        # stays offline (no metrics) rather than showing invented numbers.
        now = time.time()
        server = self._new_server(self._next_server_id(), payload.name, payload.ip_address,
                                  payload.operating_system, payload.location, False, now)
        self._log(server["id"], "info", "Server registered. No metrics yet: no monitoring agent is reporting from this server", now)
        self._create_alert(server, "info", "info", "New Server Registered",
                           f"{server['name']} ({server['ip_address']}) was added to monitoring. "
                           "It shows as offline until a monitoring agent reports from it.", now)
        self._record_point(server)
        return server

    # -- collection --------------------------------------------------------------------

    def tick(self) -> None:
        self._advance(time.time())

    def _advance(self, now: float) -> None:
        local = self.servers.get(self.local_id) if self.local_id else None
        if local:
            try:
                local.update(self.collector.sample())
                local["last_heartbeat"] = now
                self._evaluate_thresholds(local, now)
            except Exception as exc:  # keep the previous reading if one read fails
                print(f"[serverpulse] metrics read failed: {exc!r}")
        self.ticks.append(now)
        for server in self.servers.values():
            self._record_point(server)
        self.last_tick = now

    def _record_point(self, server: dict) -> None:
        online = server["status"] == "online" and server["cpu"] is not None
        self.history[server["id"]].append((
            server["cpu"] if online else None,
            server["memory"] if online else None,
            server["disk"] if online else None,
            server["network_upload"] if online else None,
            server["network_download"] if online else None,
        ))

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

            def avg(values: list[float], digits: int = 1) -> Optional[float]:
                return round(sum(values) / len(values), digits) if values else None

            out_points.append({
                "timestamp": iso(ticks[b_end - 1]),
                "cpu": avg(sums["cpu"]),
                "memory": avg(sums["memory"]),
                "disk": avg(sums["disk"]),
                "network_upload": avg(sums["up"], 2),
                "network_download": avg(sums["down"], 2),
            })

        return {
            "range": range_key,
            "interval_seconds": bucket * TICK_SECONDS,
            "points": out_points,
        }


state = MonitoringState()


async def collector() -> None:
    """Background task: take a real reading every TICK_SECONDS."""
    while True:
        await asyncio.sleep(TICK_SECONDS)
        try:
            state.tick()
        except Exception as exc:  # keep the collector alive whatever happens
            print(f"[serverpulse] collector error: {exc!r}")


@asynccontextmanager
async def lifespan(_: FastAPI):
    await asyncio.to_thread(state.bootstrap)
    task = asyncio.create_task(collector())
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
            "upload": round(sum(s["network_upload"] for s in online), 2),
            "download": round(sum(s["network_download"] for s in online), 2),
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
