// Grover search on two qubits: one iteration finds the marked state. Expect 10 on almost every shot.
OPENQASM 3.0;
include "stdgates.inc";
qubit[2] q;
bit[2] c;
// prepare: all four states with equal amplitude
h q[0];
h q[1];
// oracle: flip the phase of 10 (q[1] = 1, q[0] = 0)
x q[0];
cz q[0], q[1];
x q[0];
// diffuser: reflect every amplitude about the mean
h q[0];
h q[1];
x q[0];
x q[1];
cz q[0], q[1];
x q[0];
x q[1];
h q[0];
h q[1];
// measure both qubits
c = measure q;
