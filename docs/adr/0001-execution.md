# 0001 · Independent batch and session backends

Proposed for review. CI jobs need reproducibility and termination. Interactive sessions need continuous input and predictable latency. Use Actions for bounded repository CI and trial an operator-controlled KVM host for sessions. A single hosted-runner backend would couple interaction to job lifetime and account quotas. The proposed split requires independent health checks and an available interactive host. Revisit after the live trial.
