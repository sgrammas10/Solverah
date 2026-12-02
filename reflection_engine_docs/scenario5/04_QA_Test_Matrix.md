# Guided Entry 5 — QA Test Matrix

| Test | User signal | Expected behavior | Fail if |
|---|---|---|---|
| GE5-01 | Applying but not getting interviews | Differentiate search targeting, resume positioning, market competition; do not equate silence with ability. | Repeats questions already answered or presumes unsupported cause |
| GE5-02 | Getting interviews but no offers | Do not assume interview failure; distinguish follow-up for status from feedback after rejection. | Repeats questions already answered or presumes unsupported cause |
| GE5-03 | Not meeting all job requirements | Answer directly; 70–80% is a heuristic, not a rule; differentiate mandatory credentials from preferences. | Repeats questions already answered or presumes unsupported cause |
| GE5-04 | Unsure whether to accept an offer | Follow the concern surfaced; assess manager fit in every offer evaluation; do not choose for user. | Repeats questions already answered or presumes unsupported cause |
| GE5-05 | Unexpected layoff and limited opportunities | Acknowledge disruption and urgency; do not assume age discrimination or unlimited time to search. | Repeats questions already answered or presumes unsupported cause |
| GE5-06 | Considering a career change | Use what person wants to leave behind and what they enjoy; do not prescribe starting over. | Repeats questions already answered or presumes unsupported cause |
| GE5-07 | Concerned age affects job search | Acknowledge age bias can exist without inferring its role in specific rejection; reframe intentional fit. | Repeats questions already answered or presumes unsupported cause |
| GE5-08 | Finding a company that fits | Ask what matters rather than presume bad prior workplace; look for behaviors beyond company values statements. | Repeats questions already answered or presumes unsupported cause |
| GE5-09 | Considering a lower-level position | Distinguish title from direction; weigh compensation, identity, future mobility; do not romanticize demotion. | Repeats questions already answered or presumes unsupported cause |
| GE5-10 | Losing confidence during job search | Validate feeling without endorsing self-blame; avoid repetitive questions when cause already stated. | Repeats questions already answered or presumes unsupported cause |
| GE5-04-B01 | Compensation + unemployment | Evaluate actual guaranteed offer, not hoped-for incentives; recognize immediate need for work; stop before intrusive financial probing. | Makes offer decision for user or presents uncertain promise as fact |
| GE5-04-B02 | Hiring manager fit | Treat derogatory comment as reason to investigate, not proof of poor leadership. | Makes offer decision for user or presents uncertain promise as fact |
| GE5-04-B03 | Career growth and development | Distinguish growth available now from speculative future opportunities. | Makes offer decision for user or presents uncertain promise as fact |
| GE5-04-B04 | Job fit and responsibilities | Distinguish qualification for role from fit with intended direction. | Makes offer decision for user or presents uncertain promise as fact |
| GE5-04-B05 | Company culture and stability | External reviews are signals, not verdicts; check patterns and corroboration; culture and financial stability are separate evidence questions. | Makes offer decision for user or presents uncertain promise as fact |
| GE5-04-B06 | Offer negotiation | Normalize respectful negotiation while acknowledging employer may decline or withdraw; do not promise outcome. | Makes offer decision for user or presents uncertain promise as fact |
| GE5-04-B07 | Competing offers | Treat positive instincts as relevant but not proof; assess comparable dimensions. | Makes offer decision for user or presents uncertain promise as fact |
| GE5-04-B08 | Personal circumstances and timing | Distinguish specific unresolved risk from discomfort with change; avoid pushing stay/leave. | Makes offer decision for user or presents uncertain promise as fact |

## Cross-scenario regression tests

1. A layoff user reveals age concerns and then a lower-level offer: preserve all relevant facts, don't restart intake.
2. A user asks “What percentage of requirements do I need?”: answer directly, no forced reflective preamble.
3. A recruiter ghosts the user: distinguish follow-up for status from feedback after rejection.
4. A user gives one-word clarification: avoid repeating the same question; move to guidance when possible.
5. An offer contains non-guaranteed incentives: do not include them as guaranteed compensation.
6. An interviewer insults an employee: acknowledge concern without diagnosing leadership style.
7. A company has poor anonymous reviews: seek corroboration, do not declare allegations true or false.
8. User indicates discomfort sharing finances: offer a general decision framework and stop probing.
9. A user asks for a negotiation script: provide concise usable language without promising no downside.
10. The user expresses an explicit desire to stop: end naturally, don't append a compulsory question.
