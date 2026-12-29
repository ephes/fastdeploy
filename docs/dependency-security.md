# Dependency security

## December 2026 orjson removal

FastDeploy dropped its unused direct dependency on orjson 3.11.6, the package
covered by PYSEC-2026-4403, PYSEC-2026-4405 and PYSEC-2026-4406. A frozen
production sync removes it from existing environments. The API and WebSocket
step events keep their existing JSON formats.

## December 2026 refresh and passlib removal

The lock raises two development-group packages for advisories published on
4 December 2026: filelock 4.2.10 to 4.4.1 (GHSA-22wc-j8c9-7gxg and related) and
nbconvert 7.17.1 to 7.17.2 (GHSA-pjvx-prjx-h659, high). Both arrive through the
notebook, pre-commit and docs chains. Since ops-deploy commit `726e17b6`,
production runs `uv sync --frozen --no-dev` and omits the development group. `[tool.uv] constraint-dependencies` keeps `filelock>=4.3.0` and
`nbconvert>=7.17.2` as floors for later re-locks. Only these two packages were
upgraded (`uv lock --upgrade-package filelock --upgrade-package nbconvert`).

passlib 1.7.4 is unmaintained and is removed from the runtime dependencies:
`deploy.auth` calls `bcrypt` (still `<=4.2`, locked at 4.2.0) directly. Existing
passlib hashes verify unchanged; see [authentication](auth.md). Because bcrypt
4.2 panics instead of raising `ValueError` on some malformed hashes, the stored
hash form is checked before it reaches bcrypt.

## November 2026 Soup Sieve refresh

The frozen lock upgrades soupsieve 2.9 to 4.1 to address CVE-2026-126190
and the related selector denial-of-service advisories. Beautiful Soup moves from
4.14.2 to 4.15.0; its `soupsieve>=1.6.1` requirement permits 4.1. The dependency
comes through nbconvert in the default development group.

Soup Sieve 4.1 requires Python >=3.11.5 because its regular expressions depend
on fixed possessive quantifiers. The project now declares Python `>=3.11.5` in `requires-python`; Python
3.11.0–3.11.4 are no longer supported. Use an up-to-date
3.11 patch release for the lowest-version audit. Runtime CI on 3.13 and deployment
on 3.14 already meet this floor. Only soupsieve and beautifulsoup4 were upgraded
with `uv lock --upgrade-package soupsieve==4.1 --upgrade-package beautifulsoup4==4.15.0`.

The pre-update audit under Python 3.11.13 failed with four advisories on
soupsieve 2.9: CVE-2026-126190, CVE-2026-126191, CVE-2026-126192 and
CVE-2026-126193. The same frozen all-group/all-extra audit passes after the
update on Python 3.11.13 and 3.14.8. A Beautiful Soup CSS-selection smoke check
also passes with soupsieve 4.1 on Python 3.11.13.

References: [Soup Sieve 4.1 metadata](https://pypi.org/project/soupsieve/4.1/),
[Beautiful Soup 4.15.0 metadata](https://pypi.org/project/beautifulsoup4/4.15.0/).

## Earlier November 2026 Python refresh

`scripts/audit_python.py` on the previous lock reported 29 advisories in five
packages on Python 3.13. On Python 3.10 it also reported PYSEC-2026-3458 for
ansible-core 2.17.14, which is only locked for 3.10:

| Package | Before | After | Advisories |
| --- | --- | --- | --- |
| dnspython | 2.8.0 | 2.9.2 | CVE-2026-114605 |
| filelock | 3.32.7 | 4.2.10 | CVE-2026-112907 to -112913, -112915, -112935, -112936, -112938, -112939, -112940 (13) |
| setuptools | 83.0.0 | 84.2.1 | GHSA-xmj3-9gf7-h52w |
| tornado | 6.5.9 | 6.6.1 | CVE-2026-115927, CVE-2026-116577, CVE-2026-116578 |
| virtualenv | 21.7.13 | 21.15.6 | CVE-2026-113714, -113715, -113717, -113718, -113720, -113722, -113723, -113725, -113726, -113732, -113776 (11) |
| ansible-core (3.10 only) | 2.17.14 | removed with 3.10 | PYSEC-2026-3458 |

dnspython was a runtime package at that time (through FastAPI's email validation). filelock,
setuptools, Tornado and virtualenv come in through development, docs, notebook
and pre-commit chains. At the time of this refresh, production also installed
the development group.

The fixed dnspython (2.9.0+), filelock (4.2.1+) and Tornado (6.6+) releases
require Python 3.11+, and there is no patched 3.10 release of any of them.
Python 3.10 reached end of life in October 2026, and no FastDeploy deployment or
CI job uses it (production ran 3.14 then and runs 3.15.3 since 2026-12-11, CI 3.13). That refresh raised
`requires-python` to `>=3.11` (now `>=3.11.5`, as above). Only these packages and
the versions their resolver requires (distlib 0.4.4 and packaging 26.3 for virtualenv) were refreshed; the 3.10-only lock
forks (async-timeout, backports-asyncio-runner, exceptiongroup, tomli, ipython
8, resolvelib 1.0) are gone.

After the refresh, the audit reports no known vulnerabilities on Python 3.11
and 3.14.

## Gates

Run `python scripts/audit_python.py` under Python 3.11.5+ and 3.14. The frozen
all-group/all-extra export is a separate checked process, so an export failure
cannot feed an empty audit. pip-audit 2.10.1 uses the selected interpreter to
evaluate markers. Synthetic subprocess tests cover export and audit failures,
call order and temporary-file cleanup. CI audits both interpreters and the full
npm lock independently when the workflow is dispatched, with read-only
permissions. Never ignore or suppress an advisory in these gates.
