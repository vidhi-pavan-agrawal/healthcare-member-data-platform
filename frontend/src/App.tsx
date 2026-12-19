import { useState, useCallback } from 'react';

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

// Minimal admin/status view: ingest runs, record counts, rejected rows.
// Deliberately thin — no worklist UI is required by the brief.
export default function App() {
  const [adminKey, setAdminKey] = useState('');
  const [summary, setSummary] = useState<Summary | null>(null);
  const [runs, setRuns] = useState<IngestionRun[]>([]);
  const [rejected, setRejected] = useState<RejectedRecord[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const headers = { 'X-Admin-Key': adminKey };
      const [summaryRes, runsRes, rejectedRes] = await Promise.all([
        fetch(`${API_BASE}/v1/admin/summary`, { headers }),
        fetch(`${API_BASE}/v1/admin/ingestion-runs`, { headers }),
        fetch(`${API_BASE}/v1/admin/rejected-records`, { headers }),
      ]);
      if (!summaryRes.ok) throw new Error(`summary: ${summaryRes.status}`);
      setSummary(await summaryRes.json());
      setRuns((await runsRes.json()).data ?? []);
      setRejected((await rejectedRes.json()).data ?? []);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [adminKey]);

  return (
    <div style={{ fontFamily: 'system-ui, sans-serif', maxWidth: 960, margin: '2rem auto', padding: '0 1rem' }}>
      <h1>Coastal Bend MDM — Admin</h1>
      <p style={{ color: '#555' }}>Ingestion runs, golden-record counts, and rejected rows. Read-only.</p>

      <div style={{ display: 'flex', gap: 8, marginBottom: '1.5rem' }}>
        <input
          type="password"
          placeholder="Admin API key"
          value={adminKey}
          onChange={(e) => setAdminKey(e.target.value)}
          style={{ flex: 1, padding: '0.5rem' }}
        />
        <button onClick={load} disabled={loading || !adminKey}>
          {loading ? 'Loading…' : 'Load status'}
        </button>
      </div>

      {error && <p style={{ color: 'crimson' }}>Error: {error}</p>}

      {summary && (
        <section style={{ marginBottom: '2rem' }}>
          <h2>Summary</h2>
          <ul>
            <li>Golden members: {summary.member_count}</li>
            <li>Claims: {summary.claim_count}</li>
            <li>Completed ingestion runs: {summary.completed_runs}</li>
            <li>Failed ingestion runs: {summary.failed_runs}</li>
            <li>Open rejected rows: {summary.open_rejected_count}</li>
          </ul>
        </section>
      )}

      {runs.length > 0 && (
        <section style={{ marginBottom: '2rem' }}>
          <h2>Ingestion runs</h2>
          <table width="100%" cellPadding={6} style={{ borderCollapse: 'collapse' }}>
            <thead>
              <tr style={{ textAlign: 'left', borderBottom: '1px solid #ccc' }}>
                <th>File</th>
                <th>Status</th>
                <th>Accepted</th>
                <th>Rejected</th>
                <th>Completed</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id} style={{ borderBottom: '1px solid #eee' }}>
                  <td>{r.file_name}</td>
                  <td>{r.status}</td>
                  <td>{r.accepted_records}</td>
                  <td>{r.rejected_records}</td>
                  <td>{r.completed_at ? new Date(r.completed_at).toLocaleString() : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {rejected.length > 0 && (
        <section>
          <h2>Rejected records</h2>
          <table width="100%" cellPadding={6} style={{ borderCollapse: 'collapse' }}>
            <thead>
              <tr style={{ textAlign: 'left', borderBottom: '1px solid #ccc' }}>
                <th>File</th>
                <th>Record ref</th>
                <th>Error code</th>
                <th>Reason</th>
                <th>Review status</th>
              </tr>
            </thead>
            <tbody>
              {rejected.map((r) => (
                <tr key={r.id} style={{ borderBottom: '1px solid #eee' }}>
                  <td>{r.source}</td>
                  <td>{r.record_ref}</td>
                  <td>{r.error_code}</td>
                  <td>{r.reason}</td>
                  <td>{r.review_status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
