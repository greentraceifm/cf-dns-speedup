# CFIP changes

Use one `CFIP-YYYYMMDD-NNN` identifier per logical change, including it in every commit and its `docs/releases/` record. Use short-lived branches, review the staged diff and keep private receipts outside Git. Run `CFIP_REQUIRE_REAL_FLOCK=1 bash tests/run-all-regression-tests.sh` on Linux. Require successful CI on the actual commit before release. See [operations](docs/cfip-v3-operations.zh-CN.md).
