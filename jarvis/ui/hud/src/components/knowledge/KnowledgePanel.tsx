import { useState } from 'react';

interface RAGResult {
  id: string;
  text: string;
  kind: string;
  source: string;
  score: number;
}

export function KnowledgePanel({ token }: { token: string | null }) {
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<RAGResult[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [searched, setSearched] = useState(false);

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    const q = query.trim();
    if (!q || loading) return;
    setLoading(true);
    setError(null);
    setSearched(true);
    try {
      const res = await fetch(`/api/rag/query?q=${encodeURIComponent(q)}&top_k=5`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!res.ok) throw new Error('RAG query failed');
      const data = await res.json();
      setResults(data.results || []);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Query failed');
      setResults([]);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="panel">
      <h2 className="text-xs font-bold uppercase tracking-widest mb-3" style={{ color: 'var(--text-dim)' }}>
        Knowledge (RAG)
      </h2>
      <form onSubmit={handleSearch} className="flex gap-2 mb-3">
        <input
          value={query}
          onChange={e => setQuery(e.target.value)}
          placeholder="Query memory to see retrieval results..."
          className="flex-1"
          disabled={loading}
        />
        <button type="submit" className="btn btn-approve" disabled={loading || !query.trim()}>
          {loading ? '...' : 'Query'}
        </button>
      </form>
      {error && <div className="text-xs mb-2" style={{ color: 'var(--danger)' }}>{error}</div>}
      <div className="space-y-2 max-h-80 overflow-y-auto">
        {!searched && (
          <p className="text-xs" style={{ color: 'var(--text-dim)' }}>
            Enter a query to inspect hybrid dense+sparse+rerank retrieval results with scores.
          </p>
        )}
        {searched && results.length === 0 && !loading && !error && (
          <p className="text-xs" style={{ color: 'var(--text-dim)' }}>No results found.</p>
        )}
        {results.map((r) => (
          <div key={r.id} className="p-2 rounded text-xs" style={{ background: 'var(--bg-elev)', border: '1px solid var(--card-border)' }}>
            <div style={{ color: 'var(--text)' }}>{r.text}</div>
            <div className="mt-1 flex gap-2" style={{ color: 'var(--text-dim)' }}>
              <span className="font-mono">{r.kind}</span>
              <span>from {r.source}</span>
              <span style={{ color: 'var(--accent)' }}>score: {r.score.toFixed(3)}</span>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
