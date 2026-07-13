//! Real hot-path logic (Master Prompt §0.8, §13 Phase 10).
//!
//! This crate stayed an inert proof-of-binding stub until profiling
//! `BM25Index.search()` at realistic RAG scale (5,000-20,000 docs, ~150
//! tokens/doc) showed a real, algorithm-irreducible-in-Python cost: even
//! after the Python-level fix (cached per-document term counts + a
//! postings index that narrows candidates to only documents sharing a
//! query term - see `jarvis/rag/sparse_retriever.py`), rescoring every
//! remaining candidate against every query term is a tight numeric inner
//! loop that is meaningfully faster compiled than interpreted at that
//! scale. That loop, and only that loop, moves here.
//!
//! `bm25_score` must produce byte-for-byte the same ranking as
//! `BM25Index._score_python` given the same inputs - this is a speed
//! optimization, not a behavior change (§0.2 in spirit). It is never a
//! hard dependency: `jarvis/rag/_hotpath_bridge.py` falls back to the
//! pure-Python scorer whenever this extension isn't built, and falls back
//! again at runtime if this function ever raises.
//!
//! Nothing else moves into this crate without its own profiling result
//! (§0.8) - `ping` from the original stub is gone because it was never a
//! real code path and its job (proving the binding builds and links) is
//! now proven by `bm25_score` itself being callable from Python.

use pyo3::prelude::*;
use std::collections::HashMap;

/// Scores every candidate document against `query_terms` using Okapi
/// BM25 and returns the top `top_k` (doc_id, score) pairs, descending by
/// score. `candidates` is already narrowed to documents sharing at least
/// one query term (the postings index does that filtering in Python) -
/// this function does not need to know about the rest of the corpus.
#[pyfunction]
#[pyo3(signature = (query_terms, candidates, df, n_docs, avg_len, k1, b, top_k))]
#[allow(clippy::too_many_arguments)]
fn bm25_score(
    query_terms: Vec<String>,
    candidates: Vec<(String, HashMap<String, i64>, i64)>,
    df: HashMap<String, i64>,
    n_docs: i64,
    avg_len: f64,
    k1: f64,
    b: f64,
    top_k: usize,
) -> Vec<(String, f64)> {
    let safe_avg_len = if avg_len > 0.0 { avg_len } else { 1.0 };
    let mut scores: Vec<(String, f64)> = Vec::with_capacity(candidates.len());

    for (doc_id, term_counts, doc_len) in candidates.into_iter() {
        let doc_len_f = if doc_len > 0 { doc_len as f64 } else { 1.0 };
        let mut score = 0.0f64;

        for term in &query_terms {
            let df_t = *df.get(term).unwrap_or(&0);
            if df_t == 0 {
                continue;
            }
            let tf = *term_counts.get(term).unwrap_or(&0);
            if tf == 0 {
                continue;
            }
            let idf = (1.0 + (n_docs as f64 - df_t as f64 + 0.5) / (df_t as f64 + 0.5)).ln();
            let denom = tf as f64 + k1 * (1.0 - b + b * doc_len_f / safe_avg_len);
            score += idf * (tf as f64 * (k1 + 1.0)) / denom;
        }

        if score > 0.0 {
            scores.push((doc_id, score));
        }
    }

    scores.sort_by(|a, other| {
        other
            .1
            .partial_cmp(&a.1)
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    scores.truncate(top_k);
    scores
}

#[pymodule]
fn jarvis_hotpath(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bm25_score, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn term_counts(pairs: &[(&str, i64)]) -> HashMap<String, i64> {
        pairs.iter().map(|(k, v)| (k.to_string(), *v)).collect()
    }

    #[test]
    fn higher_term_frequency_ranks_first() {
        let df = term_counts(&[("quick", 2), ("fox", 2)]);
        let candidates = vec![
            ("doc_a".to_string(), term_counts(&[("quick", 1), ("fox", 1)]), 9),
            ("doc_b".to_string(), term_counts(&[("quick", 2), ("fox", 1)]), 6),
        ];

        let result = bm25_score(
            vec!["quick".to_string(), "fox".to_string()],
            candidates,
            df,
            3,
            7.0,
            1.5,
            0.75,
            10,
        );

        assert_eq!(result[0].0, "doc_b");
        assert_eq!(result.len(), 2);
    }

    #[test]
    fn non_matching_candidate_is_excluded_not_zero_scored() {
        let df = term_counts(&[("rust", 1)]);
        let candidates = vec![
            ("doc_a".to_string(), term_counts(&[("rust", 1)]), 3),
            ("doc_c".to_string(), term_counts(&[("weather", 1)]), 3),
        ];

        let result = bm25_score(
            vec!["rust".to_string()],
            candidates,
            df,
            2,
            3.0,
            1.5,
            0.75,
            10,
        );

        let ids: Vec<&str> = result.iter().map(|(id, _)| id.as_str()).collect();
        assert_eq!(ids, vec!["doc_a"]);
    }

    #[test]
    fn empty_candidates_returns_empty() {
        let result = bm25_score(
            vec!["x".to_string()],
            vec![],
            HashMap::new(),
            0,
            0.0,
            1.5,
            0.75,
            5,
        );
        assert!(result.is_empty());
    }

    #[test]
    fn top_k_truncates_results() {
        let df = term_counts(&[("a", 3)]);
        let candidates = vec![
            ("d1".to_string(), term_counts(&[("a", 1)]), 2),
            ("d2".to_string(), term_counts(&[("a", 2)]), 2),
            ("d3".to_string(), term_counts(&[("a", 3)]), 2),
        ];

        let result = bm25_score(vec!["a".to_string()], candidates, df, 3, 2.0, 1.5, 0.75, 2);
        assert_eq!(result.len(), 2);
    }
}
