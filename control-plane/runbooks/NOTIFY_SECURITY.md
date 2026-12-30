# Customer notification — security incident (DPA 72h)

> Disclosure template. Send within 72 hours of incident **confirmation**
> (spec §7.8 / DPA). Legal review recommended before sending; do not
> speculate — state confirmed facts only.

Subject: [SECURITY NOTICE] AgentNative incident INC-<id> — action required

Hello <org contact>,

We are writing to notify you of a security incident affecting the
AgentNative control plane.

- Confirmed at: <UTC>
- Exposure window: <UTC> to <UTC>
- What happened: <confirmed description — no speculation>
- Data involved: <e.g. operator email addresses, org traffic metadata,
  cluster identifiers>. Secrets (operator credentials, ingest keys, pull
  credentials) are stored hashed or AES-256-GCM sealed; <state whether any
  secret material is believed exposed>.
- What we have done: <containment: revocations, rotations, disabled accounts>
- What you must do: <rotate ingest keys / re-register pull credentials /
  review your audit export at GET /v1/audit for <window>>
- What we will do: <remediation, follow-up report date>

We will send a follow-up report by <date>. Direct questions to
<security contact>.

— <operator name>, control plane operations
