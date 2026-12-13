// Refused example: the service accepts no loops, so it fails this job as unsupported_program.
OPENQASM 3.0;
include "stdgates.inc";
qubit[2] q;
bit[2] c;
// prepare: put q[0] in an equal superposition
h q[0];
// refused: this for loop; unroll it by hand and the circuit runs
for uint i in [0:1] {
  cx q[0], q[1];
}
// measure both qubits
c = measure q;
