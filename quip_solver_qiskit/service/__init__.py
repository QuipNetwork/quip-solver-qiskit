"""The local HTTP job service: submit a circuit, poll its state, read its result.

Each job runs through ``quip-solver-qiskit --solve`` in a subprocess; the
service itself never parses OpenQASM.
"""
