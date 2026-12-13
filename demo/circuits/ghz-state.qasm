// GHZ state: three qubits entangled at once. Expect 000 and 111, about half each.
OPENQASM 3.0;
include "stdgates.inc";
qubit[3] q;
bit[3] c;
// prepare: put q[0] in an equal superposition
h q[0];
// entangle: pass q[0]'s state down the chain
cx q[0], q[1];
cx q[1], q[2];
// measure all three qubits
c = measure q;
