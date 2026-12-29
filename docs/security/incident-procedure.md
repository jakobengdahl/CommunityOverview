# Security incident procedure

**Status:** Current (process), owner-maintained
**Applies to:** the open-source core in this repository and the container images
built from it (`core` and `gateway`)
**Related:** [`SECURITY.md`](../../SECURITY.md),
[threat models](../governance/threat-models/README.md),
[release SBOM evidence](../DEPLOYMENT_CONTRACT.md#release-sbom-evidence),
[product liability note](product-liability.md)

This is a practical procedure for a one-person maintainer team. It says what to
do, in what order, and which legal clocks start when. It is not legal advice;
where a reporting duty is unclear, report early and ask counsel afterwards.

---

## 1. What counts as an incident

Treat any of these as a security incident and start this procedure:

- A vulnerability report received through GitHub private vulnerability reporting
  or the security e-mail contact (see `SECURITY.md`).
- Evidence that a vulnerability in this code is **being actively exploited**
  anywhere, whether in our own deployments or a third party's.
- A compromise of the supply chain: a leaked signing or registry credential, a
  malicious dependency, a tampered image, a compromised GitHub account or CI
  runner.
- Unauthorised access to, or loss of, data in a deployment we operate.

## 2. Severity levels

The levels match the hosted service's incident model so one scale is used
across the company.

| Level | Meaning | Examples | Target to start work |
|---|---|---|---|
| **SEV-1** | Actively exploited vulnerability, confirmed compromise, or confirmed personal-data breach | RCE exploited in the wild; leaked registry credential used; data exfiltrated | Immediately, same day |
| **SEV-2** | Serious vulnerability with a realistic attack path, not known to be exploited | Auth bypass, SSRF to metadata, injection reachable without login | Within 1 working day |
| **SEV-3** | Vulnerability with limited impact or hard preconditions | Needs an already privileged account; information leak of low value | Within 5 working days |
| **SEV-4** | Hardening or hygiene finding with no demonstrated impact | Missing header, outdated but unaffected dependency | Next normal planning round |

Anything that is SEV-1 **also** triggers the reporting check in section 5.
When unsure between two levels, pick the higher one; downgrade later and note why.

## 3. Triage (first hours)

1. **Record it.** Open a private GitHub Security Advisory draft for the issue (or
   use the one the reporter opened). Note the time you became aware: this is
   hour 0 for every legal clock below. Mirror the incident as a Task in the
   maintainers' internal planning graph, which is where the incident record and
   its timeline are kept.
2. **Acknowledge the reporter** within 3 working days (sooner for SEV-1).
3. **Reproduce** against the latest `main` and the latest release. Identify the
   affected versions, components and image digests.
4. **Set the severity** using the table above.
5. **Ask the two reporting questions** now, not later:
   - Is it actively exploited, or is it a severe incident affecting the security
     of the product? Then the CRA clock (section 5.1) is running.
   - Does it involve personal data in a deployment we operate? Then the GDPR
     clock (section 5.2) is running.

## 4. Containment, fix and recovery

- **Contain first.** Rotate any exposed credential, revoke tokens, disable the
  affected feature by configuration, or take an operated deployment offline if
  needed. Preserve logs before changing things.
- **Fix** on a private branch or in the advisory's temporary private fork. Add a
  regression test. Follow the normal review rules; for SEV-1 the owner may
  merge with a shortened review and record that decision.
- **Release** a fixed version and publish new images. The release build produces
  fresh SBOMs (see [release SBOM evidence](../DEPLOYMENT_CONTRACT.md#release-sbom-evidence)).
- **Tell users.** Publish the GitHub Security Advisory (request a CVE through it
  where appropriate) and a release note with upgrade or mitigation steps. Credit
  the reporter if they agree.
- **Disclose** in coordination with the reporter: default embargo 90 days from
  acknowledgement, shorter if the issue is being exploited.
- **Learn.** Within 5 working days of closing a SEV-1 or SEV-2, write a short
  blameless review on the incident Task: timeline, root cause, what changes.

## 5. Who to notify, and when

### 5.1 EU Cyber Resilience Act (CRA) — Art. 14

The CRA reporting obligations **apply from 11 September 2026**. They fall on the
*manufacturer* of a product with digital elements made available on the EU
market. Whether and how they bind this project depends on how the core is
distributed and monetised (free open-source software supplied outside a
commercial activity is largely outside the CRA; a commercial distribution is
not). Until counsel has confirmed the position, **follow these timelines for
every actively exploited vulnerability and every severe incident** in the core.

Reports go through the **ENISA single reporting platform** and are addressed to
the **CSIRT designated as coordinator** in the Member State of our main
establishment (Sweden; expected to be CERT-SE, confirm before first use) and,
through the platform, to ENISA.

| What | Actively exploited vulnerability | Severe incident affecting the security of the product |
|---|---|---|
| **Early warning** | within **24 hours** of becoming aware | within **24 hours** of becoming aware |
| **Notification** (general nature, measures taken, sensitivity) | within **72 hours** of becoming aware | within **72 hours** of becoming aware |
| **Final report** (description, severity, root cause, fixes) | within **14 days** after a corrective or mitigating measure is available | within **one month** after the incident notification |

Also, after becoming aware, inform the **users** of the affected product (and,
where appropriate, the public) about the issue and the mitigations they can
apply. A published GitHub Security Advisory with clear upgrade steps is the
normal channel.

### 5.2 GDPR — Art. 33 and 34 (personal-data breaches)

This applies only where we act as controller for personal data, for example a
deployment we operate ourselves. A vulnerability in the code alone is not a
personal-data breach.

- **Notify IMY** (Integritetsskyddsmyndigheten, the Swedish data protection
  authority) through its breach-report e-service **within 72 hours** of becoming
  aware, unless the breach is unlikely to result in a risk to people. If not
  all facts are known, notify in phases.
- **Notify the affected people** without undue delay when the breach is likely
  to result in a **high risk** to them (Art. 34).
- Where we process data for someone else (as processor), tell that controller
  **without undue delay** so they can meet their own duties.
- **Document every breach** on the incident Task, including the ones not
  reported and why (Art. 33(5)).

### 5.3 Others

- The **reporter**: status at least every 14 days until closed.
- **Downstream operators and integrators** we know of: privately before public
  disclosure when the fix is ready, if there is a realistic risk to them.
- **Upstream projects**: if the root cause is in a dependency, report it to them
  privately.

## 6. One-page checklist

```
[ ] Hour 0 recorded (advisory draft + planning-graph Task)
[ ] Severity set (SEV-1..4)
[ ] CRA question answered: actively exploited / severe incident?   -> 24 h / 72 h / 14 d or 1 month
[ ] GDPR question answered: personal data in a deployment we operate? -> IMY 72 h, people if high risk
[ ] Contained (credentials rotated, feature disabled, logs preserved)
[ ] Fix merged, release cut, SBOMs produced
[ ] Advisory published, users told how to upgrade or mitigate
[ ] Reporter credited (if wanted), embargo respected
[ ] Review written on the Task (SEV-1/2)
```
