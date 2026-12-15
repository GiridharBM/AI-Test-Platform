# Publication Handling

## Where the research work lives

The publication artifacts are kept in the local, **untracked** `research-runs/`
directory. They include the finalized Phase 8G manuscript and supporting
reports, the Phase 8H-A venue analysis, and the Phase 8H-B EASE 2027, JSS,
IEEE TSE, and ICST preparation packages.

They are intentionally excluded from the public GitHub repository.

## Why they are not in the public repository

1. **Quarantined fixture.** `research-runs/` contains the `FX-GUARD` fixture
   pack, whose README and packaged assertions are inconsistent. The pack must
   not be uploaded to GitHub, Zenodo, Figshare, institutional repositories, or
   any artifact system until independently reconciled.
2. **Double-anonymous review.** The EASE 2027 package is prepared for
   double-anonymous review. Linking the public GitHub identity to the
   manuscript before submission would compromise anonymity.
3. **Not submitted.** No venue has been selected and no submission has been
   made. Author metadata, declarations, copyright choices, and registration
   remain the author's decisions.

## Rules

- Do not commit `research-runs/` or any quarantined fixture pack.
- Do not upload the `FX-GUARD` pack to any external service.
- Do not claim the fixture pack is fully reproducible.
- Do not invent author names, affiliations, emails, ORCID, funding, conflicts,
  or declarations.
- Do not submit to more than one venue at a time.
- If publication artifacts are later made public, release a sanitized package
  that excludes the quarantined pack and has been checked for anonymity.

## Current status

- Phase 8G manuscript: complete and locally verified.
- Phase 8H-A venue analysis: complete.
- Phase 8H-B EASE 2027 package: prepared and validated locally.
- JSS draft/checklist: prepared; not submitted.
- IEEE TSE assessment: not recommended as an immediate target.
- ICST 2027: closed; next-cycle plan prepared.
- **No submission, registration, payment, or external artifact upload has
  occurred.**
