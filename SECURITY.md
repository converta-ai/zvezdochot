# Security policy

Please **do not open public issues for vulnerabilities.** Use GitHub's
"Report a vulnerability" (Security → Advisories) on this repository instead.

In scope: the app (`app/`), scripts, compose and LiteLLM configuration in this repo —
auth bypass, secret exposure, SSRF from agent hand-ins, approval-queue bypass, sandbox or
egress-guard escapes.

Out of scope: vulnerabilities in upstream projects (LiteLLM, Postgres, Claude Code…) — report
those upstream; misconfiguration of your own tunnel or identity proxy.

We aim to acknowledge reports within 7 days.
