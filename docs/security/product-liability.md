# Product liability note: software as a product

> **Not legal advice — needs counsel review.** This note records our current
> reading so we can plan. Confirm every point with counsel before relying on it.

**Status:** Current (working note)
**Related:** [`SECURITY.md`](../../SECURITY.md),
[incident procedure](incident-procedure.md),
[release SBOM evidence](../DEPLOYMENT_CONTRACT.md#release-sbom-evidence)

## What changes

The EU **Product Liability Directive (EU) 2024/2853** replaces the 1985
directive. Its transposition deadline was **9 December 2026**, and it applies to
products placed on the market or put into service after that date. Sweden
implements it through a **new product liability act (produktansvarslag)**. Per
our tracking, the new act enters into force on **1 January 2027**; *confirm the
date against the published SFS before relying on it.*

The key change for us: **software is explicitly a "product"**, however it is
supplied, so this includes installed software, container images, software as a
service and AI systems. Liability is **strict**: an injured person does not have
to prove fault, only that the product was defective, the damage, and the causal
link (and courts can presume defectiveness in some situations, for example when
the evidence is technically complex or the manufacturer does not disclose it).

## What damage is covered

Compensation can be claimed by a natural person for:

- **death or personal injury**, including medically recognised harm to
  psychological health;
- **damage to property**, except the defective product itself and property used
  exclusively for professional purposes;
- **destruction or corruption of data** that is not used for professional
  purposes.

Pure business losses between companies stay a matter of contract.

## When software is "defective"

A product is defective when it does not provide the safety a person is entitled
to expect. For software the assessment explicitly takes into account (Art. 7):

- the ability to keep learning or change after deployment;
- **relevant product safety requirements, including cybersecurity
  requirements** (such as those in the Cyber Resilience Act), so an unfixed
  security vulnerability can make the product defective.

Separately, the manufacturer **cannot rely on the defence that the defect arose
after the product was placed on the market** when the defect is due to a
**missing software update or upgrade** that was within its control and needed
to maintain safety (Art. 11(2)(c)). In practice: not shipping a needed security
fix keeps the manufacturer liable.

## What it means for us

- **Open-source core.** Free and open-source software developed or supplied
  *outside a commercial activity* is excluded from the directive. Anyone who
  supplies the core, or a product that includes it, in the course of a
  commercial activity is likely to be treated as its manufacturer. Counsel to
  confirm where the line falls for this repository.
- **No contractual escape toward consumers.** Liability toward natural persons
  **cannot be excluded or limited by contract**, licence or terms of service.
  The MIT licence's warranty disclaimer does not change this where the
  directive applies.
- **Long tail.** A claim must be brought within 3 years of the injured person
  becoming aware of the damage, defect and manufacturer, and expires 10 years
  after the product was placed on the market (25 years for latent personal
  injury) (Art. 16-17), so evidence must be kept.

## Mitigations we rely on

| Mitigation | Where it lives |
|---|---|
| Coordinated vulnerability handling and security updates for the latest release | [`SECURITY.md`](../../SECURITY.md), [incident procedure](incident-procedure.md) |
| **SBOM per image build**: SPDX 2.3 and CycloneDX 1.6 for the `core` and `gateway` images, retained 90 days as the `release-evidence-<commit_sha>-<run_id>-<run_attempt>` CI artifact | [release SBOM evidence](../DEPLOYMENT_CONTRACT.md#release-sbom-evidence) |
| Logs and records that show what was shipped when, and what was fixed | CI runs, GitHub Security Advisories, release notes |
| Documentation of intended use, configuration and safe operation | [`docs/`](../README.md), [deployment guide](../DEPLOYMENT_GUIDE.md) |
| Insurance | **Open:** check whether liability insurance covering software products (including consumer data loss) is needed |

Note on SBOM retention: the CI artifact store keeps SBOMs for 90 days. Because
claims can come years later, longer archiving of SBOMs for released versions is
an open follow-up.

## Open questions for counsel

1. When does supplying this open-source core count as a commercial activity,
   and who is then the manufacturer?
2. Confirm the Swedish act's SFS number and entry-into-force date.
3. How long must we retain SBOMs, logs and release records to defend a claim?
4. Is product liability insurance advisable?
