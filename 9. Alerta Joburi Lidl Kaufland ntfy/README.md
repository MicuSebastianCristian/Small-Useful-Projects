# Alertă joburi Lidl și Kaufland Brașov (ntfy)

Trimite o notificare ntfy, cu link direct, când apare un job nou la Lidl sau Kaufland în Brașov sau pe o rază de 25 km. Verifică între 07:00 și 22:59, ora României.

```mermaid
flowchart LR
    A[GitHub Actions] --> B[API cariere.lidl.ro<br/>și cariere.kaufland.ro<br/>toate joburile din țară]
    B --> C{Brașov<br/>sau sub 25 km?}
    C --> D{Nou față de<br/>state.json?}
    D -- da --> E[Notificare ntfy<br/>cu link]
```

- **Topic ntfy:** `garsoniere-bv-9e88aef5` (sau secretul `NTFY_TOPIC`).
- **De ce nu folosește filtrul de locație al site-ului:** la Lidl, pentru Brașov întoarce 0 rezultate chiar și la 200 km, deși există joburi în zonă. Distanța e calculată în `check.py`.
- **Frecvență:** programat la 15 minute, dar GitHub sare des peste rulări, deci pot trece câteva ore între verificări.
- **Test manual:** Actions > Joburi Lidl si Kaufland Brasov > Run workflow (bifează *debug* ca să nu trimită notificări).
- **Oprire:** Actions > Joburi Lidl si Kaufland Brasov > ⋯ > Disable workflow.
