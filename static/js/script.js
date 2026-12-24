/* ==========================================================================
   ServerPulse – dashboard client
   Vanilla JavaScript: hash routing, Fetch API, Chart.js charts.
   Every metric shown on screen comes from the FastAPI backend.
   ========================================================================== */

'use strict';

/* --------------------------------------------------------------------------
   Constants
   -------------------------------------------------------------------------- */

const THRESHOLDS = {
    cpu: { warning: 70, critical: 85 },
    memory: { warning: 75, critical: 90 },
    disk: { warning: 80, critical: 90 },
};

const PAGES = {
    overview: { title: 'Overview', nav: 'overview' },
    servers: { title: 'Servers', nav: 'servers' },
    server: { title: 'Server Details', nav: 'servers' },
    performance: { title: 'Performance', nav: 'performance' },
    alerts: { title: 'Alerts', nav: 'alerts' },
    settings: { title: 'Settings', nav: 'settings' },
};

const DEFAULT_SETTINGS = { auto_refresh: true, refresh_interval: 30, default_view: 'overview' };
const SETTINGS_KEY = 'serverpulse.settings';

const LEVEL_LABEL = { normal: 'Normal', warning: 'Warning', critical: 'Critical' };
const HEALTH_LABEL = { healthy: 'Healthy', warning: 'Warning', critical: 'Critical', offline: 'Offline' };
const SEVERITY_LABEL = { critical: 'Critical', warning: 'Warning', info: 'Informational' };
const SEVERITY_ICON = { critical: 'octagon-alert', warning: 'triangle-alert', info: 'info' };
const RANGE_LABEL = { '15m': 'Last 15 minutes', '1h': 'Last 1 hour', '6h': 'Last 6 hours', '24h': 'Last 24 hours' };
const TIMELINE_ICON = {
    status: 'arrow-left-right',
    warning: 'triangle-alert',
    critical: 'octagon-alert',
    recovery: 'circle-check',
    info: 'info',
    heartbeat: 'heart-pulse',
};

const COLORS = {
    blue: '#5794f2',
    purple: '#b877d9',
    cyan: '#33b5e5',
    green: '#73bf69',
    orange: '#ff9830',
};

/* --------------------------------------------------------------------------
   Application state
   -------------------------------------------------------------------------- */

const state = {
    route: { page: 'overview', id: null },
    settings: { ...DEFAULT_SETTINGS },
    servers: [],
    serversFetchedAt: 0,
    alerts: [],
    activeAlerts: [],
    alertIndex: new Map(),
    charts: {},
    perf: { range: '1h', server: 'all' },
    srvFilters: { q: '', status: 'all', os: 'all', sort: 'default' },
    alFilters: { severity: 'all', server: 'all', status: 'all' },
    refreshTimer: null,
    pending: 0,
    lastUpdated: null,
    modalAlertId: null,
};

/* --------------------------------------------------------------------------
   DOM and formatting helpers
   -------------------------------------------------------------------------- */

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, (c) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
}

function icons() {
    if (window.lucide) window.lucide.createIcons();
}

function setText(id, text) {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = text;
    el.classList.remove('skeleton');
}

function setHTML(id, html) {
    const el = document.getElementById(id);
    if (!el) return;
    el.innerHTML = html;
    el.classList.remove('skeleton');
}

function levelOf(metric, value) {
    if (value === null || value === undefined) return null;
    const t = THRESHOLDS[metric];
    if (value > t.critical) return 'critical';
    if (value >= t.warning) return 'warning';
    return 'normal';
}

function fmtPct(value) {
    return value === null || value === undefined ? '—' : `${Number(value).toFixed(1)}%`;
}

function fmtMbps(value) {
    if (value === null || value === undefined) return '—';
    if (value >= 1000) return `${(value / 1000).toFixed(2)} Gbps`;
    return `${Number(value).toFixed(value < 1 ? 2 : 1)} Mbps`;
}

function fmtMbpsParts(value) {
    if (value === null || value === undefined) return { num: '—', unit: '' };
    if (value >= 1000) return { num: (value / 1000).toFixed(2), unit: 'Gbps' };
    return { num: Number(value).toFixed(value < 1 ? 2 : 1), unit: 'Mbps' };
}

function fmtAxisMbps(value) {
    if (value >= 1000) return `${(value / 1000).toFixed(1)}G`;
    if (value >= 10 || value === 0) return `${Math.round(value)}`;
    return `${+Number(value).toFixed(value < 1 ? 2 : 1)}`;  // idle links carry well under 1 Mbps
}

function fmtTime(iso, withSeconds = false) {
    const d = new Date(iso);
    return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', ...(withSeconds ? { second: '2-digit' } : {}) });
}

function fmtDateTime(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    return d.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function fmtDate(iso) {
    return new Date(iso).toLocaleDateString([], { month: 'short', day: 'numeric', year: 'numeric' });
}

function timeAgo(iso) {
    if (!iso) return '—';
    const seconds = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
    if (seconds < 10) return 'just now';
    if (seconds < 60) return `${seconds}s ago`;
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `${minutes}m ago`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours}h ${minutes % 60}m ago`;
    const days = Math.floor(hours / 24);
    return `${days}d ${hours % 24}h ago`;
}

function fmtDuration(seconds) {
    if (seconds === null || seconds === undefined) return '—';
    const d = Math.floor(seconds / 86400);
    const h = Math.floor((seconds % 86400) / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    if (d > 0) return `${d}d ${h}h ${m}m`;
    if (h > 0) return `${h}h ${m}m`;
    return `${Math.max(m, 0)}m`;
}

/* Reusable HTML fragments ---------------------------------------------------- */

function healthBadge(health) {
    return `<span class="badge badge--${health}">${HEALTH_LABEL[health] || health}</span>`;
}

function severityBadge(severity) {
    return `<span class="badge badge--${severity}">${SEVERITY_LABEL[severity] || severity}</span>`;
}

function alertStatusBadge(alert) {
    return alert.resolved
        ? '<span class="badge badge--resolved">Resolved</span>'
        : '<span class="badge badge--active">Active</span>';
}

function usageCell(metric, value) {
    if (value === null || value === undefined) return '<span class="usage usage--none">—</span>';
    const level = levelOf(metric, value);
    return `<div class="usage" title="${LEVEL_LABEL[level]}">
        <span class="usage-value">${Number(value).toFixed(1)}%</span>
        <div class="usage-track"><div class="usage-fill is-${level}" style="width:${Math.min(100, value)}%"></div></div>
    </div>`;
}

function serverCell(server, showId = false) {
    return `<a href="#/servers/${encodeURIComponent(server.id)}" class="server-cell">
        <span class="server-cell-icon"><i data-lucide="server"></i></span>
        <span><span class="server-cell-name">${esc(server.name)}</span>${showId ? `<span class="server-cell-id">${esc(server.id)}</span>` : ''}</span>
    </a>`;
}

function emptyRow(colspan, message, icon = 'search-x') {
    return `<tr class="row-empty"><td colspan="${colspan}"><i data-lucide="${icon}"></i>${esc(message)}</td></tr>`;
}

/* --------------------------------------------------------------------------
   API client
   -------------------------------------------------------------------------- */

class ApiError extends Error {
    constructor(message, status) {
        super(message);
        this.status = status;
    }
}

function apiErrorMessage(data, status) {
    const detail = data && data.detail;
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail) && detail.length) {
        return detail.map((d) => String(d.msg || '').replace(/^Value error,\s*/i, '')).join(' ');
    }
    return `Request failed with HTTP ${status}.`;
}

async function api(path, { method = 'GET', body, timeout = 10000 } = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    let response;
    try {
        response = await fetch(path, {
            method,
            headers: body ? { 'Content-Type': 'application/json' } : {},
            body: body ? JSON.stringify(body) : undefined,
            signal: controller.signal,
            cache: 'no-store',
        });
    } catch (err) {
        throw new ApiError(
            err.name === 'AbortError'
                ? 'The ServerPulse backend took too long to respond.'
                : 'Cannot reach the ServerPulse backend. Check that the application is running.',
            0,
        );
    } finally {
        clearTimeout(timer);
    }

    let data = null;
    try { data = await response.json(); } catch { /* empty or non-JSON body */ }
    if (!response.ok) throw new ApiError(apiErrorMessage(data, response.status), response.status);
    return data;
}

function indexAlerts(list) {
    list.forEach((alert) => state.alertIndex.set(alert.id, alert));
}

/* --------------------------------------------------------------------------
   Toast notifications
   -------------------------------------------------------------------------- */

function toast(type, title, message = '') {
    const icon = { success: 'circle-check', error: 'circle-x', info: 'info' }[type] || 'info';
    const el = document.createElement('div');
    el.className = `toast toast--${type}`;
    el.innerHTML = `<i data-lucide="${icon}" class="toast-icon"></i>
        <div><div class="toast-title">${esc(title)}</div>${message ? `<div class="toast-msg">${esc(message)}</div>` : ''}</div>`;
    $('#toastStack').appendChild(el);
    icons();
    setTimeout(() => {
        el.classList.add('leaving');
        el.addEventListener('animationend', () => el.remove(), { once: true });
    }, type === 'error' ? 6000 : 3800);
}

/* --------------------------------------------------------------------------
   Charts
   -------------------------------------------------------------------------- */

function hexToRgba(hex, alpha) {
    const n = parseInt(hex.slice(1), 16);
    return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

function areaGradient(color) {
    return (context) => {
        const { ctx, chartArea } = context.chart;
        if (!chartArea) return hexToRgba(color, 0.1);
        const gradient = ctx.createLinearGradient(0, chartArea.top, 0, chartArea.bottom);
        gradient.addColorStop(0, hexToRgba(color, 0.22));
        gradient.addColorStop(1, hexToRgba(color, 0));
        return gradient;
    };
}

function setupChartDefaults() {
    if (!window.Chart) return;
    Chart.defaults.color = '#8d95a5';
    Chart.defaults.font.family = "'Inter', system-ui, sans-serif";
    Chart.defaults.font.size = 11.5;
    Chart.defaults.borderColor = 'rgba(139, 148, 158, 0.10)';
}

/**
 * Create (once) and return a line chart.
 * series: [{ key, label, color }], unit: '%' or 'Mbps'
 */
function getChart(canvasId, series, unit) {
    if (state.charts[canvasId]) return state.charts[canvasId];
    const canvas = document.getElementById(canvasId);
    if (!canvas) return null;
    if (!window.Chart) {
        canvas.parentElement.innerHTML = '<div class="chart-fallback">Charts could not be loaded. Check the internet connection for the Chart.js CDN.</div>';
        return null;
    }

    const chart = new Chart(canvas, {
        type: 'line',
        data: {
            labels: [],
            datasets: series.map((s) => ({
                label: s.label,
                data: [],
                borderColor: s.color,
                backgroundColor: areaGradient(s.color),
                fill: true,
                borderWidth: 2,
                tension: 0.25,
                pointRadius: 0,
                pointHoverRadius: 4,
                pointBackgroundColor: s.color,
                pointHoverBackgroundColor: s.color,
                pointHoverBorderColor: '#171b23',
                pointHoverBorderWidth: 2,
                spanGaps: false,
            })),
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: { duration: 450 },
            interaction: { mode: 'index', intersect: false },
            plugins: {
                legend: {
                    display: series.length > 1,
                    position: 'top',
                    align: 'end',
                    labels: { usePointStyle: true, pointStyle: 'circle', boxWidth: 6, boxHeight: 6, padding: 14, color: '#c0c6d2' },
                },
                tooltip: {
                    backgroundColor: '#1e232d',
                    borderColor: '#323a49',
                    borderWidth: 1,
                    titleColor: '#e8ebf1',
                    bodyColor: '#c0c6d2',
                    padding: 10,
                    cornerRadius: 4,
                    usePointStyle: true,
                    boxWidth: 7,
                    boxHeight: 7,
                    callbacks: {
                        title: (items) => (items.length ? fmtDateTime(chart.$timestamps[items[0].dataIndex]) : ''),
                        label: (item) => {
                            const v = item.raw;
                            if (v === null || v === undefined) return ` ${item.dataset.label}: no data`;
                            return ` ${item.dataset.label}: ${unit === '%' ? fmtPct(v) : fmtMbps(v)}`;
                        },
                    },
                },
            },
            scales: {
                x: {
                    grid: { display: false },
                    border: { display: false },
                    ticks: { maxTicksLimit: 6, maxRotation: 0, autoSkip: true, autoSkipPadding: 16 },
                },
                y: {
                    beginAtZero: true,
                    max: unit === '%' ? 100 : undefined,
                    border: { display: false },
                    grid: { color: 'rgba(139, 148, 158, 0.10)' },
                    ticks: {
                        maxTicksLimit: 5,
                        callback: (v) => (unit === '%' ? `${v}%` : fmtAxisMbps(v)),
                    },
                },
            },
        },
    });
    chart.$timestamps = [];
    chart.$keys = series.map((s) => s.key);
    state.charts[canvasId] = chart;
    return chart;
}

function updateChart(chart, points, range) {
    if (!chart) return;
    const withSeconds = range === '15m';
    chart.data.labels = points.map((p) => fmtTime(p.timestamp, withSeconds));
    chart.$timestamps = points.map((p) => p.timestamp);
    chart.$keys.forEach((key, i) => {
        chart.data.datasets[i].data = points.map((p) => p[key]);
    });
    chart.update();
}

const PERCENT_SERIES = {
    cpu: [{ key: 'cpu', label: 'CPU', color: COLORS.blue }],
    memory: [{ key: 'memory', label: 'Memory', color: COLORS.purple }],
    disk: [{ key: 'disk', label: 'Disk', color: COLORS.cyan }],
};
const NETWORK_SERIES = [
    { key: 'network_download', label: 'Download', color: COLORS.green },
    { key: 'network_upload', label: 'Upload', color: COLORS.orange },
];

/* --------------------------------------------------------------------------
   Routing
   -------------------------------------------------------------------------- */

function parseRoute() {
    const parts = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean);
    const [page, id] = parts;
    if (!page) return { page: state.settings.default_view, id: null };
    if (page === 'servers' && id) return { page: 'server', id: decodeURIComponent(id) };
    if (PAGES[page] && page !== 'server') return { page, id: null };
    return { page: 'overview', id: null };
}

function renderBreadcrumb(page, serverName) {
    const crumbs = ['<a href="#/overview">Home</a>'];
    if (page === 'server') {
        crumbs.push('<a href="#/servers">Servers</a>');
        crumbs.push(`<span class="current">${esc(serverName || 'Server Details')}</span>`);
    } else {
        crumbs.push(`<span class="current">${PAGES[page].title}</span>`);
    }
    $('#breadcrumb').innerHTML = crumbs.join('<span class="sep">/</span>');
}

function showPage(route) {
    const page = route.page;
    const sectionId = page === 'server' ? 'page-server' : `page-${page}`;
    $$('.page').forEach((section) => section.classList.toggle('active', section.id === sectionId));
    $$('.nav-link').forEach((link) => link.classList.toggle('active', link.dataset.nav === PAGES[page].nav));
    $('#pageTitle').textContent = PAGES[page].title;
    document.title = `${PAGES[page].title} · ServerPulse`;
    renderBreadcrumb(page);
    window.scrollTo({ top: 0 });
}

function onRouteChange() {
    state.route = parseRoute();
    if (state.route.page === 'server') resetServerDetails();
    showPage(state.route);
    closeSidebar();
    closeDropdowns();
    refresh();
}

/* --------------------------------------------------------------------------
   Refresh orchestration
   -------------------------------------------------------------------------- */

function setRefreshing(active) {
    state.pending += active ? 1 : -1;
    const spinning = state.pending > 0;
    $$('[data-action="refresh"]').forEach((btn) => btn.classList.toggle('spinning', spinning));
}

function showPageError(message) {
    $('#pageErrorText').textContent = message;
    $('#pageError').classList.remove('hidden');
    icons();
}

function hidePageError() {
    $('#pageError').classList.add('hidden');
}

function updateLastUpdated() {
    if (state.lastUpdated) $('#lastUpdated').textContent = state.lastUpdated.toLocaleTimeString();
}

function loadPage(page) {
    switch (page) {
        case 'overview': return loadOverview();
        case 'servers': return loadServers();
        case 'server': return loadServerDetails(state.route.id);
        case 'performance': return loadPerformance();
        case 'alerts': return loadAlerts();
        case 'settings': return loadSettingsPage();
        default: return Promise.resolve();
    }
}

/**
 * Refresh the current page plus the shared shell (notifications, backend status).
 * manual: triggered by a refresh button, so confirm the result with a toast.
 */
async function refresh({ manual = false } = {}) {
    const page = state.route.page;
    setRefreshing(true);
    const [pageResult] = await Promise.allSettled([loadPage(page), loadNotifications(), checkHealth()]);
    setRefreshing(false);

    if (page !== state.route.page) return; // user navigated away meanwhile

    if (pageResult.status === 'fulfilled') {
        hidePageError();
        state.lastUpdated = new Date();
        updateLastUpdated();
        if (manual) toast('success', 'Dashboard refreshed', 'Latest data loaded from the backend.');
    } else {
        const message = pageResult.reason?.message || 'Unexpected error while loading data.';
        showPageError(message);
        if (manual) toast('error', 'Refresh failed', message);
    }
}

function applyAutoRefresh() {
    clearInterval(state.refreshTimer);
    state.refreshTimer = null;
    if (!state.settings.auto_refresh) return;
    state.refreshTimer = setInterval(() => {
        if (!document.hidden) refresh();
    }, state.settings.refresh_interval * 1000);
}

/* --------------------------------------------------------------------------
   Page 1 – Overview
   -------------------------------------------------------------------------- */

async function loadOverview() {
    const [overview, servers, recentAlerts, history] = await Promise.all([
        api('/api/overview'),
        api('/api/servers'),
        api('/api/alerts?limit=5'),
        api('/api/metrics/history?range=1h'),
    ]);
    state.servers = servers;
    state.serversFetchedAt = Date.now();
    indexAlerts(recentAlerts);
    if (state.route.page !== 'overview') return;
    renderOverview(overview, servers, recentAlerts, history);
}

function renderOverview(ov, servers, recentAlerts, history) {
    const b = ov.health_breakdown;

    setText('ovTotal', ov.total_servers);
    setText('ovTotalDesc', `${b.healthy} healthy · ${b.warning + b.critical} need attention`);
    setText('ovOnline', ov.online_servers);
    setText('ovOnlineDesc', `${ov.availability_percent.toFixed(1)}% availability`);
    setText('ovOffline', ov.offline_servers);
    const offlineNames = servers.filter((s) => s.status === 'offline').map((s) => s.name);
    setText('ovOfflineDesc', offlineNames.length ? offlineNames.join(', ') : 'All servers are reporting');
    setText('ovAlerts', ov.active_alerts);
    setText('ovAlertsDesc', `${ov.critical_alerts} critical · ${ov.warning_alerts} warning`);

    ['cpu', 'memory', 'disk'].forEach((metric) => renderResourceCard(metric, ov.resources[metric]));

    const points = history.points;
    updateChart(getChart('ovCpuChart', PERCENT_SERIES.cpu, '%'), points, '1h');
    updateChart(getChart('ovMemChart', PERCENT_SERIES.memory, '%'), points, '1h');
    updateChart(getChart('ovNetChart', NETWORK_SERIES, 'Mbps'), points, '1h');
    setHTML('ovCpuNow', valueWithUnit(ov.resources.cpu.value, '%'));
    setHTML('ovMemNow', valueWithUnit(ov.resources.memory.value, '%'));
    const net = fmtMbpsParts(ov.network.download + ov.network.upload);
    setHTML('ovNetNow', `${net.num}<small>${net.unit}</small>`);

    $('#ovServerTable').innerHTML = servers.length
        ? servers.map((s) => `<tr>
            <td>${serverCell(s)}</td>
            <td class="mono">${esc(s.ip_address)}</td>
            <td>${esc(s.operating_system)}</td>
            <td>${usageCell('cpu', s.cpu)}</td>
            <td>${usageCell('memory', s.memory)}</td>
            <td>${usageCell('disk', s.disk)}</td>
            <td>${healthBadge(s.health)}</td>
            <td class="td-action"><a href="#/servers/${encodeURIComponent(s.id)}" class="btn btn--subtle btn--xs"><i data-lucide="eye"></i> View Details</a></td>
        </tr>`).join('')
        : emptyRow(8, 'No servers registered yet.', 'server-off');

    $('#ovAlertList').innerHTML = recentAlerts.length
        ? recentAlerts.map(alertListItem).join('')
        : '<div class="empty-mini"><i data-lucide="bell-off"></i> No alerts have been raised.</div>';

    icons();
}

function valueWithUnit(value, unit) {
    if (value === null || value === undefined) return '—';
    return `${Number(value).toFixed(1)}<small>${unit}</small>`;
}

function renderResourceCard(metric, r) {
    const card = $(`#res-${metric}`);
    const valueEl = $('[data-role="value"]', card);
    const bar = $('[data-role="bar"]', card);
    const badge = $('[data-role="status"]', card);
    const foot = $('[data-role="foot"]', card);

    valueEl.classList.remove('skeleton');
    card.dataset.level = r.value === null ? '' : r.status;
    if (r.value === null) {
        valueEl.textContent = '—';
        bar.style.width = '0%';
        badge.className = 'badge';
        badge.textContent = 'No data';
        foot.textContent = 'No online servers are reporting.';
        return;
    }
    const level = r.status;
    valueEl.textContent = r.value.toFixed(1);
    bar.style.width = `${Math.min(100, r.value)}%`;
    bar.className = `progress-bar is-${level}`;
    badge.className = `badge badge--${level}`;
    badge.textContent = LEVEL_LABEL[level];
    foot.innerHTML = `Highest: <strong>${esc(r.peak_server)}</strong> at <strong>${fmtPct(r.peak_value)}</strong>`;
}

function alertListItem(alert) {
    const visual = alert.resolved ? 'resolved' : alert.severity;
    const icon = alert.resolved ? 'circle-check' : SEVERITY_ICON[alert.severity];
    return `<div class="alert-item">
        <div class="alert-icon alert-icon--${visual}"><i data-lucide="${icon}"></i></div>
        <div class="alert-body">
            <div class="alert-top">
                <span class="alert-title">${esc(alert.title)}</span>
                ${severityBadge(alert.severity)}
                ${alert.resolved ? alertStatusBadge(alert) : ''}
            </div>
            <div class="alert-desc">${esc(alert.description)}</div>
            <div class="alert-meta">
                <span><i data-lucide="server"></i>${esc(alert.server_name)}</span>
                <span title="${esc(fmtDateTime(alert.timestamp))}"><i data-lucide="clock-3"></i>${fmtDateTime(alert.timestamp)} · ${timeAgo(alert.timestamp)}</span>
            </div>
        </div>
        <div class="alert-side">
            <button class="btn btn--subtle btn--xs" data-alert-view="${esc(alert.id)}"><i data-lucide="eye"></i> View</button>
        </div>
    </div>`;
}

/* --------------------------------------------------------------------------
   Page 2 – Servers
   -------------------------------------------------------------------------- */

async function loadServers() {
    const servers = await api('/api/servers');
    state.servers = servers;
    state.serversFetchedAt = Date.now();
    if (state.route.page !== 'servers') return;

    const online = servers.filter((s) => s.status === 'online').length;
    setText('srvTotal', servers.length);
    setText('srvOnline', online);
    setText('srvOffline', servers.length - online);

    populateSelect('#srvOs', 'All operating systems',
        [...new Set(servers.map((s) => s.operating_system))].sort().map((os) => [os, os]),
        state.srvFilters, 'os');
    renderServerTable();
}

/** Rebuild a <select>'s options, keeping the current choice when it still exists. */
function populateSelect(selector, allLabel, options, filterObj, key) {
    const select = $(selector);
    const values = options.map(([value]) => value);
    if (filterObj[key] !== 'all' && !values.includes(filterObj[key])) filterObj[key] = 'all';
    select.innerHTML = `<option value="all">${esc(allLabel)}</option>` +
        options.map(([value, label]) => `<option value="${esc(value)}">${esc(label)}</option>`).join('');
    select.value = filterObj[key];
}

function filteredServers() {
    const f = state.srvFilters;
    const q = f.q.trim().toLowerCase();
    let list = state.servers.filter((s) => {
        const matchesQuery = !q || s.name.toLowerCase().includes(q) || s.ip_address.includes(q);
        const matchesStatus = f.status === 'all'
            || (f.status === 'online' || f.status === 'offline' ? s.status === f.status : s.health === f.status);
        const matchesOs = f.os === 'all' || s.operating_system === f.os;
        return matchesQuery && matchesStatus && matchesOs;
    });

    if (f.sort !== 'default') {
        const [key, direction] = f.sort.split('-');
        list = [...list].sort((a, b) => {
            const av = a[key];
            const bv = b[key];
            if (av === null && bv === null) return 0;
            if (av === null) return 1; // offline servers (no data) always last
            if (bv === null) return -1;
            return direction === 'asc' ? av - bv : bv - av;
        });
    }
    return list;
}

function renderServerTable() {
    const list = filteredServers();
    $('#srvCount').textContent = `Showing ${list.length} of ${state.servers.length} servers`;
    $('#srvTable').innerHTML = list.length
        ? list.map((s) => `<tr>
            <td>${serverCell(s, true)}</td>
            <td class="mono">${esc(s.ip_address)}</td>
            <td>${esc(s.operating_system)}</td>
            <td class="td-loc">${esc(s.location)}</td>
            <td>${usageCell('cpu', s.cpu)}</td>
            <td>${usageCell('memory', s.memory)}</td>
            <td>${usageCell('disk', s.disk)}</td>
            <td>${healthBadge(s.health)}</td>
            <td class="td-action"><a href="#/servers/${encodeURIComponent(s.id)}" class="btn btn--subtle btn--xs"><i data-lucide="eye"></i> View Details</a></td>
        </tr>`).join('')
        : emptyRow(9, state.servers.length ? 'No servers match the current search and filters.' : 'No servers registered yet.');
    icons();
}

function clearServerFilters() {
    state.srvFilters = { q: '', status: 'all', os: 'all', sort: 'default' };
    $('#srvSearch').value = '';
    $('#srvStatus').value = 'all';
    $('#srvOs').value = 'all';
    $('#srvSort').value = 'default';
    renderServerTable();
}

/* Add server modal ---------------------------------------------------------------- */

const NAME_RE = /^[A-Za-z0-9._-]{3,40}$/;
const IPV4_RE = /^(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$/;

function openAddServer() {
    const form = $('#addServerForm');
    form.reset();
    $$('.invalid', form).forEach((el) => el.classList.remove('invalid'));
    $('#addServerError').classList.add('hidden');
    openModal('addServerModal');
    setTimeout(() => $('#fName').focus(), 60);
}

function showFormError(message, fieldIds = []) {
    const box = $('#addServerError');
    box.textContent = message;
    box.classList.remove('hidden');
    fieldIds.forEach((id) => $(`#${id}`).classList.add('invalid'));
}

async function submitAddServer(event) {
    event.preventDefault();
    const form = event.currentTarget;
    $$('.invalid', form).forEach((el) => el.classList.remove('invalid'));
    $('#addServerError').classList.add('hidden');

    const payload = {
        name: $('#fName').value.trim(),
        ip_address: $('#fIp').value.trim(),
        operating_system: $('#fOs').value,
        location: $('#fLocation').value.trim(),
    };

    const problems = [];
    const fields = [];
    if (!NAME_RE.test(payload.name)) {
        problems.push('Server name must be 3–40 characters: letters, numbers, "-", "_" or ".".');
        fields.push('fName');
    }
    if (!IPV4_RE.test(payload.ip_address)) {
        problems.push('Enter a valid IPv4 address, for example 10.0.1.50.');
        fields.push('fIp');
    }
    if (payload.location.length < 2) {
        problems.push('Location is required.');
        fields.push('fLocation');
    }
    if (problems.length) {
        showFormError(problems.join(' '), fields);
        return;
    }

    const submit = $('#addServerSubmit');
    submit.disabled = true;
    submit.innerHTML = '<span class="spinner"></span> Adding…';
    try {
        const server = await api('/api/servers', { method: 'POST', body: payload });
        closeModal('addServerModal');
        toast('success', 'Server added', `${server.name} (${server.ip_address}) is now being monitored.`);
        state.serversFetchedAt = 0;
        await refresh();
    } catch (err) {
        const fieldsFor409 = /IP address/i.test(err.message) ? ['fIp'] : ['fName'];
        showFormError(err.message, err.status === 409 ? fieldsFor409 : []);
    } finally {
        submit.disabled = false;
        submit.innerHTML = '<i data-lucide="plus"></i> Add Server';
        icons();
    }
}

/* --------------------------------------------------------------------------
   Page 3 – Server details
   -------------------------------------------------------------------------- */

function resetServerDetails() {
    $('#detailBody').classList.remove('hidden');
    $('#detailMissing').classList.add('hidden');
    const name = $('#dtName');
    name.textContent = 'Loading…';
    name.classList.add('skeleton');
    ['dtId', 'dtIdField', 'dtIp', 'dtOs', 'dtLocation', 'dtStatus', 'dtHeartbeat', 'dtUptime'].forEach((id) => {
        $(`#${id}`).textContent = '—';
    });
    $('#dtHealth').className = 'badge';
    $('#dtHealth').textContent = '—';
    $('#dtActivity').innerHTML = '<li class="empty-mini"><span class="spinner"></span> Loading activity…</li>';
}

async function loadServerDetails(id) {
    let server;
    let history;
    try {
        [server, history] = await Promise.all([
            api(`/api/servers/${encodeURIComponent(id)}`),
            api(`/api/servers/${encodeURIComponent(id)}/metrics?range=1h`),
        ]);
    } catch (err) {
        if (err.status === 404) {
            if (state.route.id === id) {
                $('#detailBody').classList.add('hidden');
                $('#detailMissing').classList.remove('hidden');
                renderBreadcrumb('server', 'Not found');
                icons();
            }
            return;
        }
        throw err;
    }
    if (state.route.page !== 'server' || state.route.id !== id) return;
    renderServerDetails(server, history);
}

function renderServerDetails(s, history) {
    const online = s.status === 'online';
    setText('dtName', s.name);
    setText('dtId', s.id);
    setText('dtIdField', s.id);
    setText('dtIp', s.ip_address);
    setText('dtOs', s.operating_system);
    setText('dtLocation', s.location);
    setHTML('dtStatus', `<span class="badge badge--${s.status}">${online ? 'Online' : 'Offline'}</span>`);
    setHTML('dtHeartbeat', `${fmtDateTime(s.last_heartbeat)} <span class="muted">(${timeAgo(s.last_heartbeat)})</span>`);
    setText('dtUptime', online ? fmtDuration(s.uptime_seconds) : 'Offline');
    const health = $('#dtHealth');
    health.className = `badge badge--${s.health}`;
    health.textContent = HEALTH_LABEL[s.health];
    renderBreadcrumb('server', s.name);
    document.title = `${s.name} · ServerPulse`;

    ['cpu', 'memory', 'disk'].forEach((metric) => {
        const card = $(`#dm-${metric}`);
        const value = s[metric];
        const level = levelOf(metric, value);
        card.dataset.level = level || '';
        $('[data-role="value"]', card).innerHTML = valueWithUnit(value, '%');
        const bar = $('[data-role="bar"]', card);
        bar.style.width = `${value ?? 0}%`;
        bar.className = `progress-bar${level ? ` is-${level}` : ''}`;
        const badge = $('[data-role="status"]', card);
        badge.className = `badge badge--sm badge--${level || 'offline'}`;
        badge.textContent = level ? LEVEL_LABEL[level] : 'Offline';
    });
    [['up', s.network_upload], ['down', s.network_download]].forEach(([key, value]) => {
        const parts = fmtMbpsParts(online ? value : null);
        $(`#dm-${key} [data-role="value"]`).innerHTML = online ? `${parts.num}<small>${parts.unit}</small>` : '—';
    });

    const points = history.points;
    updateChart(getChart('dtCpuChart', PERCENT_SERIES.cpu, '%'), points, '1h');
    updateChart(getChart('dtMemChart', PERCENT_SERIES.memory, '%'), points, '1h');
    updateChart(getChart('dtNetChart', NETWORK_SERIES, 'Mbps'), points, '1h');

    const heartbeat = {
        type: 'heartbeat',
        timestamp: s.last_heartbeat,
        message: online ? 'Heartbeat received from monitoring agent' : 'Last heartbeat received before the server went offline',
    };
    const events = [heartbeat, ...s.activity].slice(0, 20);
    $('#dtActivity').innerHTML = events.map((e) => `<li class="timeline-item">
        <span class="timeline-icon timeline-icon--${e.type}"><i data-lucide="${TIMELINE_ICON[e.type] || 'info'}"></i></span>
        <div>
            <div class="timeline-msg">${esc(e.message)}</div>
            <div class="timeline-time">${fmtDateTime(e.timestamp)} · ${timeAgo(e.timestamp)}</div>
        </div>
    </li>`).join('');
    icons();
}

/* --------------------------------------------------------------------------
   Page 4 – Performance
   -------------------------------------------------------------------------- */

async function loadPerformance() {
    const { range } = state.perf;
    const serverId = state.perf.server;
    const historyUrl = serverId === 'all'
        ? `/api/metrics/history?range=${range}`
        : `/api/servers/${encodeURIComponent(serverId)}/metrics?range=${range}`;

    let servers;
    let history;
    try {
        [servers, history] = await Promise.all([api('/api/servers'), api(historyUrl)]);
    } catch (err) {
        if (err.status === 404 && serverId !== 'all') {
            state.perf.server = 'all';
            return loadPerformance();
        }
        throw err;
    }
    state.servers = servers;
    state.serversFetchedAt = Date.now();
    if (state.route.page !== 'performance') return;
    if (state.perf.range !== range || state.perf.server !== serverId) return; // selection changed meanwhile

    populateSelect('#perfServer', 'All servers', servers.map((s) => [s.id, s.name]), state.perf, 'server');
    renderPerformance(history, servers);
}

function seriesStats(points, pick) {
    const values = points.map(pick).filter((v) => v !== null && v !== undefined);
    if (!values.length) return { avg: null, peak: null };
    return { avg: values.reduce((a, b) => a + b, 0) / values.length, peak: Math.max(...values) };
}

function renderPerformance(history, servers) {
    const points = history.points;
    const { range, server } = state.perf;
    const scope = server === 'all'
        ? 'All servers (average)'
        : (servers.find((s) => s.id === server)?.name || server);

    const cpu = seriesStats(points, (p) => p.cpu);
    const mem = seriesStats(points, (p) => p.memory);
    const disk = seriesStats(points, (p) => p.disk);
    const net = seriesStats(points, (p) => (p.network_upload === null ? null : p.network_upload + p.network_download));

    setText('pfCpuAvg', fmtPct(cpu.avg));
    setText('pfCpuPeak', `Peak ${fmtPct(cpu.peak)}`);
    setText('pfMemAvg', fmtPct(mem.avg));
    setText('pfMemPeak', `Peak ${fmtPct(mem.peak)}`);
    setText('pfDiskAvg', fmtPct(disk.avg));
    setText('pfDiskPeak', `Peak ${fmtPct(disk.peak)}`);
    setText('pfNetAvg', fmtMbps(net.avg));
    setText('pfNetPeak', `Peak ${fmtMbps(net.peak)}`);

    const hasData = cpu.avg !== null;
    const interval = history.interval_seconds >= 60
        ? `${Math.round(history.interval_seconds / 60)}-min intervals`
        : `${history.interval_seconds}-sec intervals`;
    $$('[data-role="perf-sub"]').forEach((el, i) => {
        const unit = i === 3 ? 'Mbps' : '%';
        el.textContent = hasData
            ? `${scope} · ${RANGE_LABEL[range]} · ${interval} · ${unit}`
            : `${scope} · no data in this range (server offline)`;
    });

    updateChart(getChart('pfCpuChart', PERCENT_SERIES.cpu, '%'), points, range);
    updateChart(getChart('pfMemChart', PERCENT_SERIES.memory, '%'), points, range);
    updateChart(getChart('pfDiskChart', PERCENT_SERIES.disk, '%'), points, range);
    updateChart(getChart('pfNetChart', NETWORK_SERIES, 'Mbps'), points, range);
}

/* --------------------------------------------------------------------------
   Page 5 – Alerts
   -------------------------------------------------------------------------- */

async function loadAlerts() {
    const [alerts, servers] = await Promise.all([api('/api/alerts'), api('/api/servers')]);
    state.alerts = alerts;
    state.servers = servers;
    state.serversFetchedAt = Date.now();
    indexAlerts(alerts);
    if (state.route.page !== 'alerts') return;

    const active = alerts.filter((a) => !a.resolved);
    setText('alTotal', alerts.length);
    setText('alCritical', active.filter((a) => a.severity === 'critical').length);
    setText('alWarning', active.filter((a) => a.severity === 'warning').length);
    setText('alResolved', alerts.filter((a) => a.resolved).length);

    populateSelect('#alServer', 'All servers', servers.map((s) => [s.id, s.name]), state.alFilters, 'server');
    renderAlertTable();
}

function filteredAlerts() {
    const f = state.alFilters;
    return state.alerts.filter((a) => (f.severity === 'all' || a.severity === f.severity)
        && (f.server === 'all' || a.server_id === f.server)
        && (f.status === 'all' || (f.status === 'resolved') === a.resolved));
}

function renderAlertTable() {
    const list = filteredAlerts();
    $('#alCount').textContent = `Showing ${list.length} of ${state.alerts.length} alerts`;
    $('#alTable').innerHTML = list.length
        ? list.map((a) => `<tr>
            <td class="mono td-nowrap">${esc(a.id)}</td>
            <td class="td-strong">${esc(a.title)}</td>
            <td><a href="#/servers/${encodeURIComponent(a.server_id)}" class="td-server">${esc(a.server_name)}</a></td>
            <td>${severityBadge(a.severity)}</td>
            <td class="td-desc">${esc(a.description)}</td>
            <td class="td-time" title="${esc(fmtDateTime(a.timestamp))}">${fmtDate(a.timestamp)}<small>${fmtTime(a.timestamp, true)}</small></td>
            <td>${alertStatusBadge(a)}</td>
            <td class="td-action"><div class="row-actions">
                ${a.resolved ? '' : `<button class="btn btn--resolve btn--xs" data-alert-resolve="${esc(a.id)}"><i data-lucide="check"></i> Mark as Resolved</button>`}
                <button class="btn btn--subtle btn--xs" data-alert-view="${esc(a.id)}"><i data-lucide="eye"></i> View Details</button>
            </div></td>
        </tr>`).join('')
        : emptyRow(8, state.alerts.length ? 'No alerts match the selected filters.' : 'No alerts have been raised.', 'bell-off');
    icons();
}

function clearAlertFilters() {
    state.alFilters = { severity: 'all', server: 'all', status: 'all' };
    $('#alSeverity').value = 'all';
    $('#alServer').value = 'all';
    $('#alStatus').value = 'all';
    renderAlertTable();
}

async function resolveAlert(alertId, button) {
    const original = button ? button.innerHTML : '';
    if (button) {
        button.disabled = true;
        button.innerHTML = '<span class="spinner"></span> Resolving…';
    }
    try {
        const updated = await api(`/api/alerts/${encodeURIComponent(alertId)}/resolve`, { method: 'PATCH' });
        state.alertIndex.set(updated.id, updated);
        toast('success', 'Alert resolved', `${updated.id} · ${updated.title} on ${updated.server_name}`);
        if (state.modalAlertId === alertId) renderAlertModal(updated);
    } catch (err) {
        if (err.status === 409) toast('info', 'Already resolved', err.message);
        else toast('error', 'Could not resolve alert', err.message);
    } finally {
        await refresh();
        // Table buttons are re-rendered by refresh(); restore a button that is still on screen.
        if (button && button.isConnected) {
            button.disabled = false;
            button.innerHTML = original;
            icons();
        }
    }
}

/* Alert details modal ------------------------------------------------------------- */

function openAlertModal(alertId) {
    const alert = state.alertIndex.get(alertId);
    if (!alert) {
        toast('error', 'Alert not found', `Alert ${alertId} is not available. Refresh and try again.`);
        return;
    }
    closeDropdowns();
    renderAlertModal(alert);
    openModal('alertModal');
}

function renderAlertModal(alert) {
    state.modalAlertId = alert.id;
    const iconWrap = $('#alertModalIcon');
    iconWrap.className = `modal-head-icon is-${alert.resolved ? 'resolved' : alert.severity}`;
    iconWrap.innerHTML = `<i data-lucide="${alert.resolved ? 'circle-check' : SEVERITY_ICON[alert.severity]}"></i>`;
    $('#alertModalTitle').textContent = alert.title;
    $('#alertModalId').textContent = alert.id;
    $('#alertModalBody').innerHTML = `
        <div><dt>Severity</dt><dd>${severityBadge(alert.severity)}</dd></div>
        <div><dt>Status</dt><dd>${alertStatusBadge(alert)}</dd></div>
        <div><dt>Server</dt><dd>${esc(alert.server_name)} <span class="mono muted">${esc(alert.server_id)}</span></dd></div>
        <div><dt>Triggered</dt><dd>${fmtDateTime(alert.timestamp)} <span class="muted">(${timeAgo(alert.timestamp)})</span></dd></div>
        <div><dt>Resolved</dt><dd>${alert.resolved_at ? fmtDateTime(alert.resolved_at) : '—'}</dd></div>
        <div class="info-desc-row"><dt>Description</dt><dd>${esc(alert.description)}</dd></div>`;
    $('#alertModalServer').setAttribute('href', `#/servers/${encodeURIComponent(alert.server_id)}`);
    $('#alertModalResolve').classList.toggle('hidden', alert.resolved);
    icons();
}

/* --------------------------------------------------------------------------
   Notifications (top bar) and backend health (sidebar)
   -------------------------------------------------------------------------- */

async function loadNotifications() {
    const active = await api('/api/alerts?status=active');
    state.activeAlerts = active;
    indexAlerts(active);

    const count = active.length;
    [$('#notifBadge'), $('#navAlertBadge')].forEach((badge) => {
        badge.textContent = count > 99 ? '99+' : count;
        badge.classList.toggle('hidden', count === 0);
    });
    $('#notifCount').textContent = `${count} active`;
    $('#notifList').innerHTML = count
        ? active.slice(0, 6).map((a) => `<div class="notif-item" data-alert-view="${esc(a.id)}">
            <div class="alert-icon alert-icon--${a.severity}"><i data-lucide="${SEVERITY_ICON[a.severity]}"></i></div>
            <div>
                <div class="notif-item-title">${esc(a.title)}</div>
                <div class="notif-item-meta">${esc(a.server_name)} · ${timeAgo(a.timestamp)}</div>
            </div>
        </div>`).join('')
        : '<div class="empty-mini"><i data-lucide="bell-off"></i> No active alerts. Everything looks good.</div>';
    icons();
}

async function checkHealth() {
    const dot = $('#systemStatusDot');
    const text = $('#systemStatusText');
    try {
        const health = await api('/api/health', { timeout: 6000 });
        dot.className = 'status-dot status-dot--pulse';
        text.textContent = 'All Systems Operational';
        return health;
    } catch (err) {
        dot.className = 'status-dot status-dot--pulse status-dot--red';
        text.textContent = 'Backend Unavailable';
        throw err;
    }
}

/* --------------------------------------------------------------------------
   Page 6 – Settings
   -------------------------------------------------------------------------- */

function readStoredSettings() {
    try {
        const stored = JSON.parse(sessionStorage.getItem(SETTINGS_KEY));
        return stored ? { ...DEFAULT_SETTINGS, ...stored } : null;
    } catch {
        return null;
    }
}

function storeSettings(settings) {
    try { sessionStorage.setItem(SETTINGS_KEY, JSON.stringify(settings)); } catch { /* storage disabled */ }
}

async function initSettings() {
    const stored = readStoredSettings();
    if (stored) state.settings = stored;
    try {
        state.settings = await api('/api/settings', { timeout: 4000 });
        storeSettings(state.settings);
    } catch {
        /* keep session/default settings; the page error banner reports the outage */
    }
    applyAutoRefresh();
}

function fillSettingsForm(settings) {
    $('#setAutoRefresh').checked = settings.auto_refresh;
    $('#setInterval').value = String(settings.refresh_interval);
    $('#setDefaultView').value = settings.default_view;
    $('#setInterval').disabled = !settings.auto_refresh;
}

async function loadSettingsPage() {
    const [settings, health] = await Promise.all([api('/api/settings'), api('/api/health')]);
    if (state.route.page !== 'settings') return;
    if (!$('#settingsForm').dataset.dirty) {
        state.settings = settings;
        storeSettings(settings);
        fillSettingsForm(settings);
    }
    setText('infoName', health.application);
    setText('infoVersion', `v${health.version}`);
    setHTML('infoBackend', `<span class="badge badge--healthy">${health.status === 'healthy' ? 'Healthy' : esc(health.status)}</span>`);
    setText('infoUptime', fmtDuration(health.uptime_seconds));
    setText('infoServers', health.monitored_servers);
    setText('infoMetrics', health.last_metrics_update ? `${fmtTime(health.last_metrics_update, true)} (${timeAgo(health.last_metrics_update)})` : '—');
    setText('infoDesc', health.description);
}

async function saveSettings(settings, message) {
    const button = $('#settingsSave');
    button.disabled = true;
    try {
        state.settings = await api('/api/settings', { method: 'PUT', body: settings });
        storeSettings(state.settings);
        fillSettingsForm(state.settings);
        delete $('#settingsForm').dataset.dirty;
        applyAutoRefresh();
        toast('success', 'Settings saved', message);
    } catch (err) {
        toast('error', 'Could not save settings', err.message);
    } finally {
        button.disabled = false;
    }
}

function settingsFromForm() {
    return {
        auto_refresh: $('#setAutoRefresh').checked,
        refresh_interval: Number($('#setInterval').value),
        default_view: $('#setDefaultView').value,
    };
}

function describeSettings(s) {
    const refreshText = s.auto_refresh ? `Auto refresh every ${s.refresh_interval}s` : 'Auto refresh off';
    return `${refreshText} · Default view: ${PAGES[s.default_view].title}`;
}

/* --------------------------------------------------------------------------
   Global search (top bar)
   -------------------------------------------------------------------------- */

let searchFocus = -1;

async function runGlobalSearch() {
    const query = $('#globalSearch').value.trim().toLowerCase();
    const box = $('#searchResults');
    if (!query) {
        box.classList.remove('open');
        return;
    }
    if (!state.servers.length || Date.now() - state.serversFetchedAt > 30000) {
        try {
            state.servers = await api('/api/servers');
            state.serversFetchedAt = Date.now();
        } catch (err) {
            box.innerHTML = `<div class="empty-mini">${esc(err.message)}</div>`;
            box.classList.add('open');
            return;
        }
    }
    if ($('#globalSearch').value.trim().toLowerCase() !== query) return; // input changed meanwhile

    const matches = state.servers.filter((s) => s.name.toLowerCase().includes(query)
        || s.ip_address.includes(query) || s.id.toLowerCase().includes(query)).slice(0, 6);

    searchFocus = -1;
    box.innerHTML = (matches.length
        ? matches.map((s) => `<div class="search-item" data-href="#/servers/${encodeURIComponent(s.id)}">
            <span class="server-cell-icon"><i data-lucide="server"></i></span>
            <div class="search-item-main">
                <div class="search-item-name">${esc(s.name)}</div>
                <div class="search-item-meta">${esc(s.ip_address)} · ${esc(s.id)}</div>
            </div>
            ${healthBadge(s.health)}
        </div>`).join('')
        : '<div class="empty-mini">No servers match your search.</div>')
        + `<div class="search-item search-item--all" data-search-all="1"><i data-lucide="list-filter"></i> Search all servers for “${esc(query)}”</div>`;
    box.classList.add('open');
    icons();
}

function goToSearchResult(item) {
    if (!item) return;
    const input = $('#globalSearch');
    if (item.dataset.searchAll) {
        state.srvFilters.q = input.value.trim();
        $('#srvSearch').value = state.srvFilters.q;
        if (location.hash === '#/servers') renderServerTable();
        else location.hash = '#/servers';
    } else {
        location.hash = item.dataset.href;
    }
    input.value = '';
    input.blur();
    $('#searchResults').classList.remove('open');
}

/* --------------------------------------------------------------------------
   Modals, dropdowns and the mobile sidebar
   -------------------------------------------------------------------------- */

function openModal(id) {
    $(`#${id}`).classList.add('open');
    document.body.style.overflow = 'hidden';
}

function closeModal(id) {
    $(`#${id}`).classList.remove('open');
    if (id === 'alertModal') state.modalAlertId = null;
    if (!$('.modal.open')) document.body.style.overflow = '';
}

function closeAllModals() {
    $$('.modal.open').forEach((modal) => closeModal(modal.id));
}

function toggleDropdown(panelId) {
    const panel = $(`#${panelId}`);
    const willOpen = !panel.classList.contains('open');
    closeDropdowns();
    if (willOpen) panel.classList.add('open');
}

function closeDropdowns() {
    $$('.dropdown.open').forEach((panel) => panel.classList.remove('open'));
}

function openSidebar() {
    $('#sidebar').classList.add('open');
    $('#sidebarBackdrop').classList.add('open');
}

function closeSidebar() {
    $('#sidebar').classList.remove('open');
    $('#sidebarBackdrop').classList.remove('open');
}

/* --------------------------------------------------------------------------
   Live clock
   -------------------------------------------------------------------------- */

function startClock() {
    const tick = () => {
        $('#overviewClock').textContent = new Date().toLocaleString([], {
            weekday: 'short', day: 'numeric', month: 'short', year: 'numeric',
            hour: '2-digit', minute: '2-digit', second: '2-digit',
        });
    };
    tick();
    setInterval(tick, 1000);
}

/* --------------------------------------------------------------------------
   Event wiring
   -------------------------------------------------------------------------- */

function bindEvents() {
    // Delegated clicks: refresh buttons, alert actions, modal close, dropdowns
    document.addEventListener('click', (event) => {
        const target = event.target;

        const refreshBtn = target.closest('[data-action="refresh"]');
        if (refreshBtn) {
            refresh({ manual: true });
            return;
        }

        const resolveBtn = target.closest('[data-alert-resolve]');
        if (resolveBtn) {
            resolveAlert(resolveBtn.dataset.alertResolve, resolveBtn);
            return;
        }

        const viewBtn = target.closest('[data-alert-view]');
        if (viewBtn) {
            openAlertModal(viewBtn.dataset.alertView);
            return;
        }

        if (target.closest('[data-close-modal]')) {
            closeModal(target.closest('.modal').id);
            return;
        }

        if (target.classList.contains('modal')) {
            closeModal(target.id);
            return;
        }

        const searchItem = target.closest('#searchResults .search-item');
        if (searchItem) {
            goToSearchResult(searchItem);
            return;
        }

        if (target.closest('.dropdown a')) closeDropdowns();
        if (!target.closest('.dropdown-wrap')) closeDropdowns();
        if (!target.closest('#searchWrap')) $('#searchResults').classList.remove('open');
    });

    $('#notifBtn').addEventListener('click', () => toggleDropdown('notifPanel'));
    $('#profileBtn').addEventListener('click', () => toggleDropdown('profilePanel'));

    // Mobile navigation
    $('#menuToggle').addEventListener('click', openSidebar);
    $('#sidebarBackdrop').addEventListener('click', closeSidebar);

    // Servers page
    $('#addServerBtn').addEventListener('click', openAddServer);
    $('#addServerForm').addEventListener('submit', submitAddServer);
    $('#srvSearch').addEventListener('input', (e) => { state.srvFilters.q = e.target.value; renderServerTable(); });
    $('#srvStatus').addEventListener('change', (e) => { state.srvFilters.status = e.target.value; renderServerTable(); });
    $('#srvOs').addEventListener('change', (e) => { state.srvFilters.os = e.target.value; renderServerTable(); });
    $('#srvSort').addEventListener('change', (e) => { state.srvFilters.sort = e.target.value; renderServerTable(); });
    $('#srvClear').addEventListener('click', clearServerFilters);

    // Performance page
    $('#perfRange').addEventListener('click', (e) => {
        const button = e.target.closest('button[data-range]');
        if (!button || button.dataset.range === state.perf.range) return;
        state.perf.range = button.dataset.range;
        $$('#perfRange button').forEach((b) => b.classList.toggle('active', b === button));
        refresh();
    });
    $('#perfServer').addEventListener('change', (e) => {
        state.perf.server = e.target.value;
        refresh();
    });

    // Alerts page
    $('#alSeverity').addEventListener('change', (e) => { state.alFilters.severity = e.target.value; renderAlertTable(); });
    $('#alServer').addEventListener('change', (e) => { state.alFilters.server = e.target.value; renderAlertTable(); });
    $('#alStatus').addEventListener('change', (e) => { state.alFilters.status = e.target.value; renderAlertTable(); });
    $('#alClear').addEventListener('click', clearAlertFilters);

    // Alert modal actions
    $('#alertModalResolve').addEventListener('click', (e) => {
        if (state.modalAlertId) resolveAlert(state.modalAlertId, e.currentTarget);
    });
    $('#alertModalServer').addEventListener('click', () => closeModal('alertModal'));

    // Settings page
    const form = $('#settingsForm');
    form.addEventListener('change', () => {
        form.dataset.dirty = '1';
        $('#setInterval').disabled = !$('#setAutoRefresh').checked;
    });
    form.addEventListener('submit', (e) => {
        e.preventDefault();
        const settings = settingsFromForm();
        saveSettings(settings, describeSettings(settings));
    });
    $('#settingsReset').addEventListener('click', () => {
        fillSettingsForm(DEFAULT_SETTINGS);
        saveSettings({ ...DEFAULT_SETTINGS }, `Defaults restored · ${describeSettings(DEFAULT_SETTINGS)}`);
    });

    // Global search
    const search = $('#globalSearch');
    let searchTimer;
    search.addEventListener('input', () => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(runGlobalSearch, 150);
    });
    search.addEventListener('focus', () => { if (search.value.trim()) runGlobalSearch(); });
    search.addEventListener('keydown', (e) => {
        const items = $$('#searchResults .search-item');
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            if (!items.length) return;
            searchFocus = (searchFocus + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
            items.forEach((item, i) => item.classList.toggle('focused', i === searchFocus));
        } else if (e.key === 'Enter') {
            e.preventDefault();
            goToSearchResult(items[searchFocus] || $('#searchResults [data-search-all]'));
        } else if (e.key === 'Escape') {
            search.blur();
            $('#searchResults').classList.remove('open');
        }
    });

    // Keyboard shortcuts
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
            closeAllModals();
            closeDropdowns();
            closeSidebar();
        }
        const typing = ['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement?.tagName);
        if (e.key === '/' && !typing && !$('.modal.open')) {
            e.preventDefault();
            search.focus();
        }
    });

    window.addEventListener('hashchange', onRouteChange);
    document.addEventListener('visibilitychange', () => {
        // Catch up immediately when the tab becomes visible again
        if (!document.hidden && state.settings.auto_refresh) refresh();
    });
}

/* --------------------------------------------------------------------------
   Start-up
   -------------------------------------------------------------------------- */

async function init() {
    setupChartDefaults();
    // Charts measure legend text when created; re-measure once the web font has loaded.
    if (document.fonts) {
        document.fonts.ready.then(() => Object.values(state.charts).forEach((chart) => chart.update('none')));
    }
    icons();
    bindEvents();
    startClock();
    await initSettings();
    if (!location.hash) history.replaceState(null, '', `#/${state.settings.default_view}`);
    onRouteChange();
}

document.addEventListener('DOMContentLoaded', init);
