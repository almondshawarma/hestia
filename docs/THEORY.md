# Hestia theory — one fundamental concept per subsystem

Decide the teaching concept *before* building each subsystem, so you build with the lens on
and capture the right measurement the first time. This table is both the physics/math index
and the video-series plan (each row ≈ one episode; build order = episode order).

| Subsystem            | Fundamental concept            | Derive                                   | Measure                          | Analyze                                | Connect (to the field) |
|----------------------|--------------------------------|------------------------------------------|----------------------------------|----------------------------------------|------------------------|
| Humidifier loop      | **Feedback control**           | bang-bang/hysteresis → PID control law   | RH step response                 | rise time, overshoot, steady-state err | reactor / beam control |
| Radiation monitor    | **Counting statistics**        | Poisson, σ = √N                          | background CPM over hours        | SNR vs integration time, detection limit | radiation safety / MDA |
| Globe dimming        | **Perceptual (log) scaling**   | Weber–Fechner, gamma ≈ 2.2               | lux vs PWM duty (VEML7700)       | perceived vs commanded                 | displays/audio log scales |
| The system (EPICS)   | **Distributed control**        | PV / IOC / Channel Access model          | latency, a live camonitor        | location-transparency demo             | ITER CODAC, accelerators |
| Curtain / blind      | **Closed-loop motion control** | steps, homing, backlash                  | commanded vs readback position   | positioning error, repeatability       | beamline motor record |
| Sleep correlation    | **Correlation vs causation**   | linear regression, confounders           | bedroom CO₂/temp vs Health sleep | r, p, controls                         | experimental design |

## Derivations
> Keep full derivations here (or link the personal site, per the sibling repos). Stubs below.

### Feedback control (humidifier)
_TODO: error e = setpoint − RH; bang-bang with deadband vs proportional; why hysteresis
prevents relay chatter; step-response metrics._

### Counting statistics (radiation)
_TODO: Poisson P(k)=λ^k e^-λ/k!, σ=√N, relative error 1/√N; integration-time tradeoff;
minimum detectable activity._

### Perceptual scaling (dimming)
_TODO: Weber–Fechner; gamma correction duty = (level)^γ; on-threshold floor._
