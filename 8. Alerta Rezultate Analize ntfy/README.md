# Alertă rezultate analize (ntfy)

Verifică **din 4 în 4 ore** dacă rezultatele analizelor de la Spitalul Sf. Constantin Brașov (TEO Health) au apărut pe [portalul de rezultate](https://spitalulsfconstantin.ro/rezultate-analize/) și trimite o notificare ntfy.

## Setare (o singură dată)

1. **Settings > Secrets and variables > Actions > New repository secret**
   - `COD_ACCES_ANALIZE`: codul de acces web de pe cererea de analize
   - opțional `COD_CERERE_ANALIZE`: codul cererii (CA); implicit `50043`
2. Notificările vin pe topicul ntfy existent (`NTFY_TOPIC` sau `garsoniere-bv-9e88aef5`).
3. Actions > Rezultate analize > **Run workflow** pentru prima verificare.

## Notificări

| Situație | Notificare |
|---|---|
| Prima verificare, încă în lucru | „Monitorizare analize pornită” |
| Rezultatele par gata | „Analizele sunt gata” (prioritate mare) |
| Portalul afișează altceva decât mesajul obișnuit | „Răspuns neașteptat de la portal” |
| Codul e respins | „Cod respins de portal” |
| Eroare tehnică (portal căzut) | o singură notificare până își revine |

## Cum funcționează

```mermaid
flowchart LR
    A[GitHub Actions<br/>din 4 în 4 ore] --> B[Portal ATLASmed<br/>VizualizareBA.aspx]
    B --> C{Răspuns portal}
    C -- gata --> D[ntfy: analizele sunt gata]
    C -- „nu este finalizată” --> E[așteaptă 4 ore]
    C --> F[state.json<br/>doar status + hash]
```

**Confidențialitate:** repo-ul e public. Codul de acces stă doar în secret, iar textul rezultatelor nu ajunge niciodată în log, în notificare sau în repo (`state.json` are doar statusul și un hash).

**Oprire:** după ce ridici rezultatele, Actions > Rezultate analize > ⋯ > Disable workflow.
