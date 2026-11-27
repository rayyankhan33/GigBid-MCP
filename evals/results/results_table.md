| Variant | Evidence Recall@5 | nDCG@10 | Unsupported claims / proposal | Judge score (1-5) | GigSim reply rate | p95 retrieval (s) | p95 proposal (s) | Cost / proposal (USD) |
|---|---|---|---|---|---|---|---|---|
| V0 naive dense | 0.637 | 0.713 | n/m | n/m | n/m | 0.03 | n/m | n/m |
| V1 decomposition | 0.716 | 0.759 | n/m | n/m | n/m | 0.02 | n/m | n/m |
| V2 hybrid | 0.748 | 0.787 | n/m | n/m | n/m | 0.03 | n/m | n/m |
| V3 rerank | 0.786 | 0.816 | n/m | n/m | n/m | 7.51 | n/m | n/m |
| V4 outcome-aware | 0.750 | 0.780 | n/m | n/m | n/m | 0.08 | n/m | n/m |
| V5 multi-vector | 0.646 | 0.723 | n/m | n/m | n/m | 0.10 | n/m | n/m |
| **V8 corrective RAG (ships)** | 0.798 | 0.828 | 0.100 | 3.90 | 0.30 | 4.12 | 878.0 | 0.0000 |

Sources: `evals/results/rag_variants.json`, `evals/results/proposal_eval_gemma_v8_gemma.json`
