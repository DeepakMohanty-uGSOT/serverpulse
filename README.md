# ServerPulse – Server Health Monitoring Dashboard

ServerPulse is a modern infrastructure monitoring dashboard for tracking the health and resource utilization of multiple servers from one centralized interface. It is built with FastAPI and vanilla JavaScript and runs as a single Docker container.

---

## 1. Introduction

ServerPulse gives administrators and DevOps engineers a single view of their server fleet:

- which servers are online and which are not,
- how much CPU, memory, disk and network capacity each one is using,
- how utilization has changed over the last 15 minutes to 24 hours, and
- which warnings and critical events need attention.

## 2. Project Description

ServerPulse is a **demonstration application**. All monitoring data is simulated by the Python backend, so it does not connect to real servers, AWS EC2 instances or external monitoring services.

When the application starts, it registers five demo servers, each representing a different infrastructure condition:

| Server | Condition |
|---|---|
| Production-Web-01 | Healthy |
| Production-API-01 | High CPU usage |
| Database-Server-01 | High memory usage |
| Staging-Server-01 | High disk usage |
| Development-Server-01 | Offline |

The backend generates 24 hours of historical metrics at startup and then updates every server's metrics every 10 seconds. Values change gradually from their previous state instead of being random on each request, so the dashboard behaves like a real monitoring tool. Alerts are raised automatically when thresholds are crossed.

All data is held in memory. There is no database and no login; ServerPulse is a single-administrator application. Restarting the application resets the data.

## 3. Features

**Overview dashboard**
- Summary cards for total, online and offline servers and active alerts
- CPU, memory and disk utilization cards with Normal / Warning / Critical status
- CPU, memory and network traffic charts for the last hour
- Server health table and the five most recent alerts

**Servers**
- Full server list with ID, IP address, operating system, location and live utilization
- Search by server name or IP address
- Filter by status (online, offline, healthy, warning, critical) and operating system
- Sort by CPU or memory usage
- Add a demo server through a validated form

**Server details**
- Server information, current status and last heartbeat
- CPU, memory, disk, network upload and network download cards
- CPU, memory and network history charts
- Activity timeline of status changes, warnings, critical events and heartbeats

**Performance analytics**
- CPU, memory, disk and network traffic charts
- Time ranges: last 15 minutes, 1 hour, 6 hours and 24 hours
- View all servers combined or a single server

**Alerts**
- Summary of total, critical, warning and resolved alerts
- Filter by severity, server and status
- Mark alerts as resolved and view alert details
- One alert per ongoing condition: an unresolved condition never produces duplicate alerts

**Settings**
- Automatic refresh on/off, refresh interval and default dashboard view
- Application name, version, backend status and description

**General**
- Manual refresh button and automatic background refresh
- Global server search, notification panel and breadcrumbs
- Loading states, error messages and success notifications
- Responsive layout for desktop, tablet and mobile

### Alert thresholds

| Metric | Normal | Warning | Critical |
|---|---|---|---|
| CPU | below 70% | 70–85% | above 85% |
| Memory | below 75% | 75–90% | above 90% |
| Disk | below 80% | 80–90% | above 90% |

A server that stops sending heartbeats raises a critical **Server Offline** alert.

## 4. Technology Stack

| Layer | Technology |
|---|---|
| Frontend | HTML5, CSS3, vanilla JavaScript |
| Charts | Chart.js |
| Icons | Lucide Icons |
| Backend | Python 3.12, FastAPI, Uvicorn |
| Templates | Jinja2 |
| Data validation | Pydantic |
| Containerization | Docker |

Chart.js, Lucide Icons and the Inter font are loaded from public CDNs, so the browser needs internet access to display charts, icons and fonts.

## 5. Application Architecture

```
┌──────────────────────────────────────────────────────────────┐
│                           Browser                            │
│   index.html  ·  style.css  ·  script.js  ·  Chart.js        │
└──────────────┬───────────────────────────────┬───────────────┘
               │ GET /  ·  /static/*           │ fetch /api/*  (JSON)
┌──────────────▼───────────────────────────────▼───────────────┐
│                  FastAPI application (app.py)                │
│                                                              │
│   Jinja2 template     Static files      REST API (/api)      │
│   rendering           (CSS, JS, images)  Pydantic models     │
│                                  │                           │
│                    ┌─────────────▼──────────────┐            │
│                    │  In-memory monitoring state│            │
│                    │  servers · history · alerts│            │
│                    │  activity · settings       │            │
│                    └─────────────▲──────────────┘            │
│                                  │ every 10 seconds          │
│                    ┌─────────────┴──────────────┐            │
│                    │  Background metric         │            │
│                    │  simulator (asyncio task)  │            │
│                    └────────────────────────────┘            │
└──────────────────────────────────────────────────────────────┘
                 One process · one container · port 8000
```

- **FastAPI** serves the HTML page (Jinja2), the static files and the JSON API from one application.
- **The simulator** runs as a background task inside the same process and updates every server's metrics, history and alerts every 10 seconds.
- **The frontend** is a single page. It uses hash-based navigation (`#/overview`, `#/servers/srv-001`, …), loads all data with the Fetch API and redraws the charts on every refresh.

## 6. Folder Structure

```
serverpulse/
│
├── static/
│   ├── css/
│   │   └── style.css          # Dark theme and responsive layout
│   │
│   ├── js/
│   │   └── script.js          # Navigation, API calls, charts, filters, modals
│   │
│   └── images/
│       └── logo.svg           # Application logo and favicon
│
├── templates/
│   └── index.html             # Dashboard page rendered by Jinja2
│
├── app.py                     # FastAPI app, simulator, alerts and REST API
│
├── requirements.txt           # Python dependencies
│
├── Dockerfile                 # Container image definition
│
└── README.md                  # Project documentation
```

## 7. Local Development Setup

Run all commands from inside the `serverpulse` folder:

```bash
cd serverpulse
```

## 8. Python Installation Requirements

- **Python 3.12** is required.
- **pip** is used to install dependencies. It comes with Python.

Check your installed version:

```bash
python3 --version
```

On Windows, use `python --version`. Download Python 3.12 from <https://www.python.org/downloads/> if needed.

## 9. Dependency Installation

Create and activate a virtual environment, then install the dependencies.

**macOS / Linux**

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

**Windows (PowerShell)**

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Dependencies installed (`requirements.txt`):

```
fastapi==0.168.4
uvicorn==0.58.0
jinja2==3.1.6
```

Pydantic is installed automatically as a dependency of FastAPI.

## 10. Running the Application

With the virtual environment active, start the application with Python:

```bash
python app.py
```

`app.py` starts Uvicorn itself when it is run directly. This is equivalent to running Uvicorn from the command line:

```bash
uvicorn app:app --host 0.0.0.0 --port 8000
```

For development with automatic reload when files change:

```bash
uvicorn app:app --reload --port 8000
```

Stop the application with `Ctrl + C`. Deactivate the virtual environment with `deactivate`.

## 11. API Endpoints

Base URL: `http://localhost:8000`

| Method | Endpoint | Description |
|---|---|---|
| GET | `/api/health` | Application health status, version and uptime |
| GET | `/api/overview` | Infrastructure summary: server counts, availability, alerts, average utilization |
| GET | `/api/servers` | All servers with current metrics and health |
| POST | `/api/servers` | Add a new demo server |
| GET | `/api/servers/{server_id}` | One server's details and recent activity |
| GET | `/api/servers/{server_id}/metrics` | One server's historical metrics |
| GET | `/api/metrics/history` | Historical metrics for all servers combined |
| GET | `/api/alerts` | All alerts, newest first |
| PATCH | `/api/alerts/{alert_id}/resolve` | Mark an alert as resolved |
| GET | `/api/settings` | Current dashboard settings |
| PUT | `/api/settings` | Update dashboard settings |

Interactive API documentation (Swagger UI) is available at `http://localhost:8000/docs`.

### Query parameters

| Endpoint | Parameter | Values | Default |
|---|---|---|---|
| `/api/servers/{server_id}/metrics` | `range` | `15m`, `1h`, `6h`, `24h` | `1h` |
| `/api/metrics/history` | `range` | `15m`, `1h`, `6h`, `24h` | `1h` |
| `/api/alerts` | `severity` | `critical`, `warning`, `info` | all |
| `/api/alerts` | `status` | `active`, `resolved` | all |
| `/api/alerts` | `server_id` | e.g. `srv-002` | all |
| `/api/alerts` | `limit` | 1–500 | all |

History responses contain at most 120 points. Longer ranges are averaged into wider intervals. In `/api/metrics/history`, CPU, memory and disk are averages across online servers, and network values are totals in Mbps.

### Examples

```bash
# Health check
curl http://localhost:8000/api/health

# Infrastructure summary
curl http://localhost:8000/api/overview

# One server and its last 6 hours of metrics
curl http://localhost:8000/api/servers/srv-002
curl "http://localhost:8000/api/servers/srv-002/metrics?range=6h"

# Unresolved critical alerts
curl "http://localhost:8000/api/alerts?severity=critical&status=active"

# Add a demo server
curl -X POST http://localhost:8000/api/servers \
  -H "Content-Type: application/json" \
  -d '{"name": "Production-Web-02", "ip_address": "10.0.1.50", "operating_system": "Ubuntu 24.04 LTS", "location": "Mumbai (ap-south-1)"}'

# Resolve an alert
curl -X PATCH http://localhost:8000/api/alerts/ALT-1004/resolve

# Update settings
curl -X PUT http://localhost:8000/api/settings \
  -H "Content-Type: application/json" \
  -d '{"auto_refresh": true, "refresh_interval": 15, "default_view": "overview"}'
```

### Request rules and status codes

- **New servers:** names are 3–40 characters (letters, numbers, `-`, `_`, `.`) and must be unique. The IP address must be a valid, unused IPv4 address.
- **Settings:** `refresh_interval` must be `10`, `15`, `30`, `60` or `120` seconds. `default_view` must be `overview`, `servers`, `performance` or `alerts`.

| Status | Meaning |
|---|---|
| `200 OK` | Request succeeded |
| `201 Created` | Server added |
| `404 Not Found` | Server or alert does not exist |
| `409 Conflict` | Duplicate server name or IP address, or the alert is already resolved |
| `422 Unprocessable Entity` | Invalid input (validation error) |

Error responses are JSON, for example:

```json
{ "detail": "Server srv-999 not found" }
```

## 12. Docker Build

The project contains a single `Dockerfile`:

```dockerfile
FROM python:3.12

WORKDIR /app

COPY requirements.txt .

RUN pip install -r requirements.txt

COPY . .

EXPOSE 8000

CMD ["python", "app.py"]
```

From inside the `serverpulse` folder, build the image:

```bash
docker build -t serverpulse:1.0 .
```

Confirm the image was created:

```bash
docker images serverpulse
```

## 13. Docker Run

Run the container in the background and publish port 8000:

```bash
docker run -d --name serverpulse -p 8000:8000 serverpulse:1.0
```

| Option | Meaning |
|---|---|
| `-d` | Run in the background |
| `--name serverpulse` | Name the container `serverpulse` |
| `-p 8000:8000` | Map host port 8000 to container port 8000 |

Useful commands:

```bash
docker ps                      # confirm the container is running
docker logs -f serverpulse     # follow application logs (Ctrl + C to stop following)
docker stop serverpulse        # stop the container
docker start serverpulse       # start it again
docker rm -f serverpulse       # remove the container
```

To use a different host port, change the left-hand number, for example `-p 9000:8000`.

## 14. Browser Access

Open the dashboard:

```
http://localhost:8000
```

| Page | URL |
|---|---|
| Overview | `http://localhost:8000/#/overview` |
| Servers | `http://localhost:8000/#/servers` |
| Server details | `http://localhost:8000/#/servers/srv-001` |
| Performance | `http://localhost:8000/#/performance` |
| Alerts | `http://localhost:8000/#/alerts` |
| Settings | `http://localhost:8000/#/settings` |
| API documentation | `http://localhost:8000/docs` |

On a remote server or cloud virtual machine, open `http://<server-ip>:8000`, and allow inbound TCP traffic on port 8000 in its firewall or security group.
