// Bernstein-Vazirani: one query recovers a hidden 4-bit string. Expect 1011 on almost every shot.
OPENQASM 3.0;
include "stdgates.inc";
qubit[5] q;
bit[4] c;
// prepare: q[4] is the ancilla, put in |-> so the oracle kicks back a phase
x q[4];
h q[4];
// prepare: the four input qubits in an equal superposition
h q[0];
h q[1];
h q[2];
h q[3];
// oracle for the hidden string 1011: one cx into the ancilla for each 1 bit (bits 0, 1 and 3)
cx q[0], q[4];
cx q[1], q[4];
cx q[3], q[4];
// undo the superposition: the inputs now hold the hidden string
h q[0];
h q[1];
h q[2];
h q[3];
// measure the inputs; bit 0 is the rightmost character of the outcome
c[0] = measure q[0];
c[1] = measure q[1];
c[2] = measure q[2];
c[3] = measure q[3];
