# NeerSetu

Groundwater DWLR monitoring: ingest → QC → fault/depletion discriminator → (analytics, forecast, alerts, RAG, governance).
See `Architechture.md` for the design.

```
make setup   # deps + DB schema
make train   # train discriminator on synthetic fault-injected series
make run     # API on :8000
make eval    # QC evaluation incl. held-out fault types
make smoke   # one-line pass/fail end-to-end check
```
