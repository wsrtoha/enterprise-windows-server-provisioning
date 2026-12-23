# ADR 0003: A simulated boot marker, not a reboot

Status: accepted for version 0.1.0.

## Context

Real server changes often need a restart before they take effect, and an operator must not mark the change active until after it. Rebooting a host is out of scope for a lab and could never run in CI.

## Decision

`restart` moves PENDING to BOOTED and writes nothing else. `resume` is allowed only from BOOTED and confirms that the stored settings still equal the profile's target before entering ACTIVE. Rollback is allowed from PENDING, BOOTED and ACTIVE and always restores the exact before-image.

## Consequences

The lab shows the ordering that matters: change, boot, confirm, and a safe rollback at every stage. It says nothing about whether a real change survives a reboot, which depends on the operating system and the setting.
