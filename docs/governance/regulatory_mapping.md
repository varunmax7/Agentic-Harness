# Regulatory mapping

**Illustrative mapping for a fictional entity ("Drona FinServ"); not legal advice.** The
theme names below (e.g. "logging, monitoring, IS audit trail") are paraphrased from the
public summaries of each source. Before any real submission, read the four source
documents in full and replace every theme name with the exact clause or paragraph
reference it corresponds to — this table is a starting point for that exercise, not a
substitute for it.

| ROC control | Evidence | RBI IT Governance Master Direction (7 Nov 2023, effective 1 Apr 2024) | CERT-In Directions (28 Apr 2022, IT Act s.70B(6)) | SEBI CSCRF (20 Aug 2024) | RBI FREE-AI Committee report (13 Aug 2025) |
|---|---|---|---|---|---|
| Hash-bound human approval before any change | `approvals` table, approval events, approval card | IT governance, change and access controls, segregation of duties | — | Protect (access and change control) | People First and Accountability sutras; human oversight |
| Tamper-evident audit log + full traces | `audit_events` chain, `roc audit verify`, Phoenix + JSONL | logging, monitoring, IS audit trail | logs of ICT systems kept for a rolling 180 days within India; clocks synchronised to NIC/NPL NTP (policy documented; synthetic environment) | Detect, Respond | Assurance pillar (auditability); Understandable by Design |
| Incident report for every run | `var/reports/*.md`, `IncidentReport` schema | incident management and reporting | cyber incidents reportable within 6 hours of noticing; each report carries a reportability triage with rationale | Respond, Recover | AI incident reporting (Annexure VI indicative form — see `ai_incident_form_mapping.md`) |
| Self-healing, breakers, escalation, HALT | healing events, breaker spans, HALT audit | business continuity and resilience | — | Recover; cyber resilience | Safety, Resilience and Sustainability sutra |
| Versioned prompts + evaluation gate before promotion | `prompts/`, `prompts.lock.yaml`, evaluation report | change management; testing before production | — | Governance, Identify | Governance and Assurance pillars (validation, testing) |
| Least-privilege tools, runbook allowlists | tool registry, validator, invariant tests | access control, least privilege | — | Protect | Protection pillar |
| Model inventory and multi-vendor fallback | `ai_system_inventory_card.md`, `config/models.yaml`, served-model logs (`ai_involvement.models_served`) | third-party and vendor risk | — | Governance (third-party risk) | Governance pillar (board-approved AI policy inputs) |
| Synthetic data only | this README, `data/` (frozen) | data protection | — | Protect (data security) | Protection pillar; DPDP Act alignment noted |

## Sources

- RBI, Master Direction on IT Governance, Risk, Controls and Assurance Practices (7 Nov 2023): https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id=12562
- CERT-In, Directions under sub-section (6) of section 70B of the IT Act, 2000 (28 Apr 2022), with FAQs: https://www.cert-in.org.in
- SEBI, Cybersecurity and Cyber Resilience Framework for SEBI Regulated Entities (20 Aug 2024): https://www.sebi.gov.in/legal/circulars/aug-2024/cybersecurity-and-cyber-resilience-framework-cscrf-for-sebi-regulated-entities-res-_85964.html
- RBI, FREE-AI Committee Report, "Framework for Responsible and Ethical Enablement of Artificial Intelligence in the Financial Sector" (13 Aug 2025): https://rbi.org.in/Scripts/PublicationReportDetails.aspx?ID=1306

## What was actually verified against source text vs. paraphrased

`ai_incident_form_mapping.md`'s field list (below) was extracted directly from the FREE-AI
report's PDF text (Annexure VI, p.83–84) — that part of this governance pack is a verified
transcription, not a paraphrase. The RBI IT Governance Master Direction, CERT-In
Directions, and SEBI CSCRF theme names in the table above were **not** re-verified against
their primary texts in this pass (no reliable text extraction was attempted for those
three); treat them as a starting hypothesis for where to look, not a confirmed citation.
