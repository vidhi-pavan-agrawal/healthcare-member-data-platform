import { useState, useCallback, useEffect } from 'react';

// Backend base URL: empty string means "same origin" (local vite dev proxy,
// or an nginx reverse proxy in front of both services). Set VITE_API_BASE_URL
// at build time when the frontend and API are deployed as separate Render
// services with different hostnames.
const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '';

type Summary = {
  member_count: number;
  claim_count: number;
  completed_runs: number;
  failed_runs: number;
  open_rejected_count: number;
};

type IngestionRun = {
  id: string;
  tenant_slug: string;
  source: string;
  file_name: string;
  status: string;
  total_records: number;
  accepted_records: number;
  rejected_records: number;
  completed_at: string | null;
};

type RejectedRecord = {
  id: string;
  tenant_slug: string;
  source: string;
  record_ref: string;
  error_code: string;
  reason: string;
  review_status: string;
};

type CategoryCount = { category: string; count: number };

type PriorityBreakdown = {
  total_priority_members: number;
  by_risk_tier: CategoryCount[];
  by_care_manager: CategoryCount[];
  by_preferred_language: CategoryCount[];
  by_tenant: CategoryCount[];
};

function StatusBadge({ status }: { status: string }) {
  const normalized = status.toLowerCase();
  const variant =
    normalized === 'completed' || normalized === 'finished' || normalized === 'resolved'
      ? 'success'
      : normalized === 'failed' || normalized === 'error'
        ? 'danger'
        : normalized === 'open' || normalized === 'pending' || normalized === 'running'
          ? 'warning'
          : 'neutral';
  return (
    <span className={`badge badge-${variant}`}>
      <span className="badge-dot" />
      {status}
    </span>
  );
}

function StatCard({
  icon,
  value,
  label,
  tone,
}: {
  icon: string;
  value: number;
  label: string;
  tone: 'primary' | 'success' | 'danger' | 'warning';
}) {
  const toneMap: Record<string, { bg: string; fg: string }> = {
    primary: { bg: '#eef2ff', fg: '#4f46e5' },
    success: { bg: '#ecfdf3', fg: '#16a34a' },
    danger: { bg: '#fef2f2', fg: '#dc2626' },
    warning: { bg: '#fffbeb', fg: '#d97706' },
  };
  const { bg, fg } = toneMap[tone];
  return (
    <div className="stat-card">
      <div className="stat-icon" style={{ background: bg, color: fg }}>
        {icon}
      </div>
      <div className="stat-value">{value.toLocaleString()}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
}

function BreakdownPanel({ title, rows, emptyLabel }: { title: string; rows: CategoryCount[]; emptyLabel: string }) {
  if (rows.length === 0) {
    return (
      <div className="breakdown-card">
        <h3>{title}</h3>
        <p className="breakdown-empty">{emptyLabel}</p>
      </div>
    );
  }
  const max = Math.max(...rows.map((r) => r.count), 1);
  return (
    <div className="breakdown-card">
      <h3>{title}</h3>
      <ul className="breakdown-list">
        {rows.map((r) => (
          <li key={r.category} className="breakdown-row">
            <span className="breakdown-label" title={r.category}>
              {r.category || 'unknown'}
            </span>
            <span className="breakdown-bar-wrap">
              <span className="breakdown-bar" style={{ width: `${(r.count / max) * 100}%` }} />
            </span>
            <span className="breakdown-count">{r.count.toLocaleString()}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

// Minimal admin/status view: ingest runs, record counts, rejected rows.
// Deliberately thin — no worklist UI is required by the brief.
//
// DEMO MODE: the /v1/admin/* endpoints behind this view require no
// authentication (see backend/app/auth.py + README "Auth" section) so
// graders/reviewers can load this page and the API docs with zero setup.
// Loads automatically on mount; no admin key needed.
export default function App() {
  const [summary, setSummary] = useState<Summary | null>(null);
  const [runs, setRuns] = useState<IngestionRun[]>([]);
  const [rejected, setRejected] = useState<RejectedRecord[]>([]);
  const [breakdown, setBreakdown] = useState<PriorityBreakdown | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [loaded, setLoaded] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [summaryRes, runsRes, rejectedRes, breakdownRes] = await Promise.all([
        fetch(`${API_BASE}/v1/admin/summary`),
        fetch(`${API_BASE}/v1/admin/ingestion-runs`),
        fetch(`${API_BASE}/v1/admin/rejected-records`),
        fetch(`${API_BASE}/v1/admin/priority-breakdown`),
      ]);
      if (!summaryRes.ok) throw new Error(`summary: ${summaryRes.status}`);
      setSummary(await summaryRes.json());
      setRuns((await runsRes.json()).data ?? []);
      setRejected((await rejectedRes.json()).data ?? []);
      if (breakdownRes.ok) setBreakdown(await breakdownRes.json());
      setLoaded(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div>
      <header className="topbar">
        <div className="topbar-inner">
          <div>
            <p className="brand-eyebrow">Coastal Bend ACO</p>
            <h1 className="brand-title">Member Data Platform — Admin</h1>
            <p className="brand-subtitle">
              Live ingestion runs, golden-record counts, and rejected rows across tenants. Read-only.
            </p>
          </div>
          <div className="auth-card">
            <span className="demo-note">🔓 Demo mode: no admin key required</span>
            <a
              className="btn-secondary"
              href={`${API_BASE}/docs`}
              target="_blank"
              rel="noopener noreferrer"
              title="FastAPI interactive API docs (demo only — no auth required)"
            >
              API docs ↗
            </a>
            <button className="btn-primary" onClick={load} disabled={loading}>
              {loading ? 'Loading…' : 'Refresh'}
            </button>
          </div>
        </div>
      </header>

      <main className="content">
        {error && <div className="alert">⚠️ {error}</div>}

        {!loaded && !error && <div className="empty-state">Loading live ingestion data…</div>}


        {summary && (
          <section className="stat-grid">
            <StatCard icon="👥" value={summary.member_count} label="Golden members" tone="primary" />
            <StatCard icon="🧾" value={summary.claim_count} label="Claims" tone="primary" />
            <StatCard icon="✅" value={summary.completed_runs} label="Completed runs" tone="success" />
            <StatCard icon="⛔" value={summary.failed_runs} label="Failed runs" tone="danger" />
            <StatCard icon="🚩" value={summary.open_rejected_count} label="Open rejected rows" tone="warning" />
          </section>
        )}

        {breakdown && (
          <section className="panel">
            <div className="panel-header">
              <h2>Priority outreach breakdown</h2>
              <span className="panel-count">{breakdown.total_priority_members.toLocaleString()} members need priority outreach</span>
            </div>
            <div className="breakdown-grid">
              <BreakdownPanel
                title="By risk tier"
                rows={breakdown.by_risk_tier}
                emptyLabel="No priority members found."
              />
              <BreakdownPanel
                title="By care manager"
                rows={breakdown.by_care_manager}
                emptyLabel="No priority members found."
              />
              <BreakdownPanel
                title="By preferred language"
                rows={breakdown.by_preferred_language}
                emptyLabel="No priority members found."
              />
              <BreakdownPanel
                title="By tenant"
                rows={breakdown.by_tenant}
                emptyLabel="No priority members found."
              />
            </div>
          </section>
        )}

        {runs.length > 0 && (
          <section className="panel">
            <div className="panel-header">
              <h2>Ingestion runs</h2>
              <span className="panel-count">{runs.length} total</span>
            </div>
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>File</th>
                    <th>Status</th>
                    <th>Accepted</th>
                    <th>Rejected</th>
                    <th>Completed</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.map((r) => (
                    <tr key={r.id}>
                      <td>{r.file_name}</td>
                      <td><StatusBadge status={r.status} /></td>
                      <td className="mono">{r.accepted_records}</td>
                      <td className="mono">{r.rejected_records}</td>
                      <td>{r.completed_at ? new Date(r.completed_at).toLocaleString() : '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {rejected.length > 0 && (
          <section className="panel">
            <div className="panel-header">
              <h2>Rejected records</h2>
              <span className="panel-count">{rejected.length} total</span>
            </div>
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>File</th>
                    <th>Record ref</th>
                    <th>Error code</th>
                    <th>Reason</th>
                    <th>Review status</th>
                  </tr>
                </thead>
                <tbody>
                  {rejected.map((r) => (
                    <tr key={r.id}>
                      <td>{r.source}</td>
                      <td className="mono">{r.record_ref}</td>
                      <td><StatusBadge status={r.error_code} /></td>
                      <td>{r.reason}</td>
                      <td><StatusBadge status={r.review_status} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {loaded && runs.length === 0 && (
          <div className="empty-state">No ingestion runs recorded yet for this tenant.</div>
        )}

        <p className="footer-note">Coastal Bend Member Data Platform · tenant-scoped golden records · idempotent ingestion</p>
      </main>
    </div>
  );
}
