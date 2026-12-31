## Summary

- What changed and why:

## Verification

- [ ] `./tests/test_all.sh` passes locally (Python tests, `yamllint --strict`, `shellcheck`, `actionlint`, `zizmor`, `gitleaks`)
- [ ] No private LAN IPs, hostnames, credentials, or SSH keys included (use RFC 5737 `192.0.2.x` in examples/tests)
- [ ] Tested on hardware (if applicable) — note UPS model, HA Core version, and UniFi OS targets:
