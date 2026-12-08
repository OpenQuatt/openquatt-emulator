# Calibrated hydraulic reference fixture (Duo v1.5)

The default remains the existing **fixed** nominal flow fixture. Use the
reference fixture for closed-loop experiments, not as a replacement for
tests whose acceptance criteria explicitly prescribe fixed flow.

```sh
python -m scripts.native_spi.run --firmware path/to/factory.bin \
  --scenario dynamics --hydraulic-profile duo-v1.5-reference
```

The same opt-in works for `lowflow`. Add `--hydraulic-factor 0.6` to
simulate greater circuit resistance (range 0..1.5, default 1.0). Both ODU
register profiles are set to V1.5 by the CLI. The report records the fixture.
Programmatic OduFleet and boiler-day overlay API users can select
`hydraulic_profile` and `hydraulic_factor` in the environment. The
`flow_lph` setting remains the fixed fixture's nominal target; it is not
a flow override in calibrated mode. Set the profile back to `fixed` to
restore that behavior.

The reference curve is Q = 1380 - 1.45 * iPWM (L/h). 562 field flow
samples, synchronized to last reported commands, cover equal iPWM 198..543
in one Duo V1.5 installation. The unrounded linear regression has R²
0.9864; the rounded curve's in-sample MAE is 8.1 L/h. The raw capture is
not committed. Extrapolation, differing commands, the single-pump factor
1/sqrt(2), a 1 s start delay and 5 s hydraulic time constant are unvalidated
synthetic assumptions. This is not a universal Quatt pump map.

R2010 (relay) and R2015 (inverse PWM; 1000 = stop) drive the common circuit.
The two pumps' reference flows are combined by root-mean-square, not
addition. Blockage sets the target to zero. A first-order response uses
guest time; R2138 is encoded by the unchanged portable ODU model, and the
existing local GPIO flow peer follows the same actual circuit flow.
A stopped or disabled pump contributes no head. Flow-switch and manual
telemetry overrides keep their existing meanings. The R2137 pump power
feedback is not calibrated by this change.

The portable header is a proposed shared source for OpenQuatt-Simulator.
It is kept beside the emulator bridge until the simulator source change is
merged; the pinned read-only ODU vendor tree and its provenance remain
unchanged. The boiler-day overlay carries a byte-identical copy. After
upstream acceptance, vendor the header from the upstream commit instead.

## Dedicated closed-loop HIL

Select the optional Ubuntu profile `flowregeling` (PR label
`hil:flowregeling`), or run `--scenario flow-regulation --hydraulic-profile
duo-v1.5-reference` with the production factory image. It measures the
unmodified firmware at 600, 800 and 1000 L/h, checks manual iPWM 500 and
AUTO takeover back to 800 L/h, and records the actual Modbus R2015
commands, selected and ODU flow, fixture flow, and PI gains. Each phase
requires an uninterrupted 60-second settled window (±25 L/h, spread ≤30
L/h), with both pumps and inverse PWM response demonstrated. The same
suite separately runs the existing lowflow/defrost/restart scenario on the
calibrated profile. The ordinary basis and extended test selections are
unchanged. These are synthetic closed-loop tests, not field validation.
