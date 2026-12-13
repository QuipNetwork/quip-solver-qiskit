// Bell pair: two entangled qubits. Expect 00 and 11, about half each; 01 and 10 are device noise.
OPENQASM 3.0;
include "stdgates.inc";
qubit[2] q;
bit[2] c;
// prepare: put q[0] in an equal superposition
h q[0];
// entangle: q[1] copies q[0]
cx q[0], q[1];
// measure both qubits
c = measure q;
