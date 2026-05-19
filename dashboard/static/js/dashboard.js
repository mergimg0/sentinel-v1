/**
 * Sentinel Dashboard — D3.js visualization panels
 * Auto-refreshes every 5 seconds via polling daemon endpoints.
 */

const BASE = '';  // relative to daemon
const MODES = ['prompt_forge', 'orange_team', 'insight_miner', 'idea_reactor', 'arch_sentinel', 'token_economist'];
const MODE_COLORS = {
    prompt_forge: '#58a6ff', orange_team: '#f0883e', insight_miner: '#a371f7',
    idea_reactor: '#3fb950', arch_sentinel: '#d29922', token_economist: '#f778ba',
};
const REFRESH_MS = 5000;

// --- Fetch Helpers ---
async function fetchJSON(path) {
    try {
        const resp = await fetch(BASE + path);
        if (!resp.ok) return null;
        return await resp.json();
    } catch { return null; }
}

// --- Panel 1: GRPO Orbit Trajectory ---
async function renderGRPOTrajectory() {
    const container = d3.select('#grpo-trajectory .chart');
    container.selectAll('*').remove();

    const allData = {};
    for (const mode of MODES) {
        const data = await fetchJSON(`/grpo/${mode}`);
        if (data && data.orbit && data.orbit.length > 0) {
            allData[mode] = data.orbit;
        }
    }

    if (Object.keys(allData).length === 0) {
        container.append('p').text('No GRPO data yet').style('color', '#8b949e');
        return;
    }

    const margin = { top: 10, right: 100, bottom: 30, left: 40 };
    const width = container.node().clientWidth - margin.left - margin.right;
    const height = 200;

    const svg = container.append('svg')
        .attr('width', width + margin.left + margin.right)
        .attr('height', height + margin.top + margin.bottom)
        .append('g').attr('transform', `translate(${margin.left},${margin.top})`);

    const maxLen = Math.max(...Object.values(allData).map(d => d.length));
    const x = d3.scaleLinear().domain([0, maxLen - 1]).range([0, width]);
    const y = d3.scaleLinear().domain([0, 1]).range([height, 0]);

    svg.append('g').attr('transform', `translate(0,${height})`).call(d3.axisBottom(x).ticks(5)).attr('class', 'axis');
    svg.append('g').call(d3.axisLeft(y).ticks(5)).attr('class', 'axis');

    for (const [mode, orbit] of Object.entries(allData)) {
        const line = d3.line().x((d, i) => x(i)).y(d => y(d));
        svg.append('path').datum(orbit).attr('class', 'line')
            .attr('d', line).attr('stroke', MODE_COLORS[mode]);

        // Label at end
        svg.append('text')
            .attr('x', x(orbit.length - 1) + 5)
            .attr('y', y(orbit[orbit.length - 1]))
            .attr('fill', MODE_COLORS[mode]).attr('font-size', 10)
            .text(mode.replace('_', ' '));
    }
}

// --- Panel 2: Mode Strategy Weights (Radar) ---
async function renderModeWeights() {
    const container = d3.select('#mode-weights .chart');
    container.selectAll('*').remove();

    // Get weights for the first available mode
    const weightsData = {};
    for (const mode of MODES) {
        const data = await fetchJSON(`/grpo/${mode}`);
        if (data && data.weights) {
            weightsData[mode] = data.weights;
        }
    }

    if (Object.keys(weightsData).length === 0) {
        container.append('p').text('No weight data').style('color', '#8b949e');
        return;
    }

    // Radar/spider chart overlaying ALL modes' weight vectors
    const size = Math.min(container.node().clientWidth, 220);
    const cx = size / 2, cy = size / 2, radius = size / 2 - 30;

    const svg = container.append('svg').attr('width', size + 140).attr('height', size + 20)
        .append('g').attr('transform', `translate(${cx + 10},${cy + 10})`);

    // Collect all unique weight names across modes
    const allAxes = [...new Set(Object.values(weightsData).flatMap(w => Object.keys(w)))];
    const angleSlice = (2 * Math.PI) / allAxes.length;

    // Draw grid circles
    [0.25, 0.5, 0.75, 1.0].forEach(level => {
        const r = radius * level;
        svg.append('circle').attr('cx', 0).attr('cy', 0).attr('r', r)
            .attr('fill', 'none').attr('stroke', '#21262d');
    });

    // Draw axes
    allAxes.forEach((axis, i) => {
        const angle = angleSlice * i - Math.PI / 2;
        const x = radius * Math.cos(angle), y = radius * Math.sin(angle);
        svg.append('line').attr('x1', 0).attr('y1', 0).attr('x2', x).attr('y2', y)
            .attr('stroke', '#30363d');
        svg.append('text').attr('x', (radius + 12) * Math.cos(angle))
            .attr('y', (radius + 12) * Math.sin(angle))
            .attr('text-anchor', 'middle').attr('dominant-baseline', 'middle')
            .attr('fill', '#8b949e').attr('font-size', 9).text(axis.substring(0, 8));
    });

    // Draw polygons for each mode
    for (const [mode, weights] of Object.entries(weightsData)) {
        const maxW = Math.max(...Object.values(weights));
        const points = allAxes.map((axis, i) => {
            const val = (weights[axis] || 0) / (maxW || 1);
            const angle = angleSlice * i - Math.PI / 2;
            return [radius * val * Math.cos(angle), radius * val * Math.sin(angle)];
        });
        const pathStr = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${p[0]},${p[1]}`).join('') + 'Z';
        svg.append('path').attr('d', pathStr).attr('class', 'radar-area')
            .attr('fill', MODE_COLORS[mode]).attr('stroke', MODE_COLORS[mode]);
    }

    // Legend
    const legend = svg.append('g').attr('transform', `translate(${radius + 20}, ${-radius})`);
    Object.keys(weightsData).forEach((mode, i) => {
        legend.append('rect').attr('x', 0).attr('y', i * 16).attr('width', 10).attr('height', 10)
            .attr('fill', MODE_COLORS[mode]).attr('rx', 2);
        legend.append('text').attr('x', 14).attr('y', i * 16 + 9)
            .attr('fill', '#c9d1d9').attr('font-size', 10).text(mode.replace('_', ' '));
    });
}

// --- Panel 3: Mode Activity ---
async function renderModeActivity() {
    const container = d3.select('#mode-activity .chart');
    container.selectAll('*').remove();

    const activityData = [];
    for (const mode of MODES) {
        const data = await fetchJSON(`/queue/${mode}`);
        if (data) {
            activityData.push({ mode, events: data.pending_events || 0 });
        }
    }

    if (activityData.length === 0) {
        container.append('p').text('No activity data').style('color', '#8b949e');
        return;
    }

    const margin = { top: 10, right: 10, bottom: 40, left: 40 };
    const width = container.node().clientWidth - margin.left - margin.right;
    const height = 180;

    const svg = container.append('svg')
        .attr('width', width + margin.left + margin.right)
        .attr('height', height + margin.top + margin.bottom)
        .append('g').attr('transform', `translate(${margin.left},${margin.top})`);

    const x = d3.scaleBand().domain(activityData.map(d => d.mode)).range([0, width]).padding(0.3);
    const y = d3.scaleLinear().domain([0, d3.max(activityData, d => d.events)]).range([height, 0]);

    svg.append('g').attr('transform', `translate(0,${height})`).call(d3.axisBottom(x).tickFormat(d => d.replace('_', '\n'))).attr('class', 'axis');
    svg.append('g').call(d3.axisLeft(y).ticks(5)).attr('class', 'axis');

    svg.selectAll('.bar').data(activityData).enter().append('rect')
        .attr('x', d => x(d.mode)).attr('y', d => y(d.events))
        .attr('width', x.bandwidth()).attr('height', d => height - y(d.events))
        .attr('fill', d => MODE_COLORS[d.mode]).attr('rx', 3);

    svg.selectAll('.count').data(activityData).enter().append('text')
        .attr('x', d => x(d.mode) + x.bandwidth() / 2).attr('y', d => y(d.events) - 5)
        .attr('text-anchor', 'middle').attr('fill', '#c9d1d9').attr('font-size', 11)
        .text(d => d.events);
}

// --- Panel 4: Injection Outcomes ---
async function renderInjectionOutcomes() {
    const container = d3.select('#injection-outcomes .chart');
    container.selectAll('*').remove();

    const outcomeData = [];
    for (const mode of MODES) {
        const data = await fetchJSON(`/context_library/${mode}`);
        if (data && data.entries) {
            const adopted = data.entries.filter(e => e.tags && e.tags.includes('adopted')).length;
            const dismissed = data.entries.filter(e => e.tags && e.tags.includes('dismissed')).length;
            if (adopted > 0 || dismissed > 0) {
                outcomeData.push({ mode, adopted, dismissed });
            }
        }
    }

    if (outcomeData.length === 0) {
        container.append('p').text('No injection outcome data yet').style('color', '#8b949e');
        return;
    }

    const margin = { top: 10, right: 10, bottom: 30, left: 100 };
    const width = container.node().clientWidth - margin.left - margin.right;
    const barH = 18;
    const height = outcomeData.length * (barH * 2 + 12);

    const svg = container.append('svg')
        .attr('width', width + margin.left + margin.right)
        .attr('height', height + margin.top + margin.bottom)
        .append('g').attr('transform', `translate(${margin.left},${margin.top})`);

    const maxVal = d3.max(outcomeData, d => Math.max(d.adopted, d.dismissed));
    const x = d3.scaleLinear().domain([0, maxVal]).range([0, width]);

    outcomeData.forEach((d, i) => {
        const y = i * (barH * 2 + 12);
        svg.append('text').attr('x', -5).attr('y', y + barH).attr('text-anchor', 'end')
            .attr('fill', '#c9d1d9').attr('font-size', 11).text(d.mode.replace('_', ' '));
        svg.append('rect').attr('x', 0).attr('y', y).attr('width', x(d.adopted)).attr('height', barH)
            .attr('class', 'bar bar-adopted').attr('rx', 3);
        svg.append('text').attr('x', x(d.adopted) + 4).attr('y', y + barH / 2 + 1)
            .attr('fill', '#3fb950').attr('font-size', 10).attr('dominant-baseline', 'middle')
            .text(`${d.adopted} adopted`);
        svg.append('rect').attr('x', 0).attr('y', y + barH + 2).attr('width', x(d.dismissed)).attr('height', barH)
            .attr('class', 'bar bar-dismissed').attr('rx', 3);
        svg.append('text').attr('x', x(d.dismissed) + 4).attr('y', y + barH + 2 + barH / 2 + 1)
            .attr('fill', '#f85149').attr('font-size', 10).attr('dominant-baseline', 'middle')
            .text(`${d.dismissed} dismissed`);
    });
}

// --- Panel 5: Scoring Distribution ---
async function renderScoringDistribution() {
    const container = d3.select('#scoring-distribution .chart');
    container.selectAll('*').remove();

    const data = await fetchJSON('/scoring/history?n=200');
    if (!data || !data.scores || data.scores.length === 0) {
        container.append('p').text('No scoring data yet').style('color', '#8b949e');
        return;
    }

    // Bucket into 10 bins [0.0-0.1, 0.1-0.2, ...]
    const bins = Array(10).fill(0);
    const labels = Array(10).fill(0).map((_, i) => `${(i/10).toFixed(1)}`);
    data.scores.forEach(s => {
        const idx = Math.min(9, Math.floor(s * 10));
        bins[idx]++;
    });

    const margin = { top: 10, right: 10, bottom: 30, left: 35 };
    const width = container.node().clientWidth - margin.left - margin.right;
    const height = 180;

    const svg = container.append('svg')
        .attr('width', width + margin.left + margin.right)
        .attr('height', height + margin.top + margin.bottom)
        .append('g').attr('transform', `translate(${margin.left},${margin.top})`);

    const x = d3.scaleBand().domain(labels).range([0, width]).padding(0.15);
    const y = d3.scaleLinear().domain([0, d3.max(bins)]).range([height, 0]);

    svg.append('g').attr('transform', `translate(0,${height})`).call(d3.axisBottom(x)).attr('class', 'axis');
    svg.append('g').call(d3.axisLeft(y).ticks(5)).attr('class', 'axis');

    // Color gradient: red (low) → yellow (mid) → green (high)
    const colorScale = d3.scaleLinear().domain([0, 4, 9]).range(['#f85149', '#d29922', '#3fb950']);

    svg.selectAll('.bar').data(bins).enter().append('rect')
        .attr('x', (d, i) => x(labels[i]))
        .attr('y', d => y(d))
        .attr('width', x.bandwidth())
        .attr('height', d => height - y(d))
        .attr('fill', (d, i) => colorScale(i))
        .attr('rx', 2);

    svg.selectAll('.count').data(bins).enter().append('text')
        .attr('x', (d, i) => x(labels[i]) + x.bandwidth() / 2)
        .attr('y', d => y(d) - 4)
        .attr('text-anchor', 'middle').attr('fill', '#c9d1d9').attr('font-size', 10)
        .text(d => d > 0 ? d : '');

    container.append('div').style('color', '#8b949e').style('font-size', '11px').style('margin-top', '4px')
        .text(`${data.scores.length} interactions scored`);
}

// --- Panel 6: Project Overview ---
async function renderProjectOverview() {
    const container = d3.select('#project-overview .chart');
    container.selectAll('*').remove();

    const projects = await fetchJSON('/projects');
    const health = await fetchJSON('/health');

    if (!projects || !health) {
        container.append('p').text('No data').style('color', '#8b949e');
        return;
    }

    const table = container.append('table').attr('class', 'project-table');
    const thead = table.append('thead').append('tr');
    ['Project', 'Status', 'Interactions', 'Port'].forEach(h => thead.append('th').text(h));

    const tbody = table.append('tbody');
    for (const [pid, info] of Object.entries(projects.projects)) {
        const row = tbody.append('tr');
        row.append('td').text(pid);
        row.append('td').attr('class', info.active ? 'active' : 'inactive')
            .text(info.active ? 'Active' : 'Registered');
        row.append('td').text(info.interactions || 0);
        row.append('td').text(info.port || '-');
    }

    // Daemon info
    container.append('div').style('margin-top', '12px').style('font-size', '12px').style('color', '#8b949e')
        .html(`Daemon PID: ${health.pid} | Port: ${health.port} | Projects: ${health.registered_projects} registered, ${health.active_projects} active`);
}

// --- Status Bar ---
async function updateStatusBar() {
    const health = await fetchJSON('/health');
    const el = document.getElementById('daemon-status');
    const projectEl = document.getElementById('project-info');

    if (health) {
        el.textContent = `Daemon: OK (PID ${health.pid})`;
        el.className = '';
        projectEl.textContent = `${health.registered_projects} project(s) | ${health.active_projects} active`;
    } else {
        el.textContent = 'Daemon: UNREACHABLE';
        el.className = 'error';
        projectEl.textContent = '';
    }
}

// --- Main Loop ---
async function refresh() {
    await updateStatusBar();
    await Promise.all([
        renderGRPOTrajectory(),
        renderModeWeights(),
        renderModeActivity(),
        renderInjectionOutcomes(),
        renderScoringDistribution(),
        renderProjectOverview(),
    ]);
}

refresh();
setInterval(refresh, REFRESH_MS);
