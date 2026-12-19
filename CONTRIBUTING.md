# Contributing to TimeTrace

TimeTrace v0.1 is unfinished. Use fictional entries in isolated installations.
Discuss changes to identifiers, schema, privacy boundaries or dependencies
before implementation. Include a migration and recovery plan for format changes.

## Review a change

1. Describe the behavior, privacy impact and compatibility risks. Add regression
   coverage and keep the change focused. Retain existing SPDX notices.
2. Run the portable checks from the repository root with Python 3.9+ and Bash.

```sh
python3 -m unittest discover -s scripts/tests -v
bash -n scripts/validate-ios.sh
shellcheck scripts/validate-ios.sh
```

3. Include new XCTest sources in the TimeTraceTests target. Use one named
   XCTestCase class per test file and conventional parameterless test methods.
   The [baseline inventory](scripts/baseline-tests.txt) protects the original
   21 identities. Additional tests are discovered recursively. Review any
   inventory changes independently of test execution.
4. Document what ran, tool versions and any unverified behavior. Follow the
   [native checklist](docs/NATIVE_ACCEPTANCE.md) for simulator and device work.
   CI requires a separate manual dispatch.
5. Inspect all staged paths, metadata and content for personal data, signing
   material and generated output. Use a public-safe commit identity. Submit
   only original work or material you have permission to contribute.

Contributions are accepted under [AGPL-3.0-only](LICENSE). Follow the
[security policy](SECURITY.md) for private disclosure.
