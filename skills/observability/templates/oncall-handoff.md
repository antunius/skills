# On-call handoff: <start> to <end>

<N> pages in <N> incidents (limit: 2). <!-- alert_review.py --handoff 12h fills in the first three sections -->

## Still firing

- **<Alert>** (<severity>): <since>, <duration> · [runbook](<link>)

## Fired and resolved

- **<Alert>** (<severity>): <when>, <duration> — <what it was>

## Without an answer

- <Alert>: was it accurate? Did someone have to act?

## In progress

- **Changes half done:** <rollback, flag turned on, extra replicas, with who undoes it and when>
- **Silences:** <alert, until when, why>
- **What to watch:** <signal, link, what would be a bad sign>
