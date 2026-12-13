# Demo brief

How to run the circuit job demo and what to show. Run it once before a meeting; the first run takes a minute or two and needs an internet connection.

## Start it

You need `git` and [uv](https://docs.astral.sh/uv/).

```sh
git clone -b demo https://gitlab.com/quip.network/quip-solver-qiskit.git
cd quip-solver-qiskit
make demo
```

`make demo` installs everything, fetches the brand fonts, starts the service on your machine and opens the page in your browser at `http://127.0.0.1:8000/`. There is no API key and no IBM account to set up. Ctrl-C in the terminal stops it.

If it says the port is already in use, run `make demo QUIP_QISKIT_PORT=8001`.

## What to show

The page is titled "Run a Quantum Circuit" and has three tabs.

**Submit** is the demo itself:

1. Click "Choose preset" under the program box and pick "Bell Pair: Two Entangled Qubits". The circuit appears with a comment on each step, and a band under it shows what the page read: qubits, classical bits, gates and measures.
2. Press Submit. The job runs in a few seconds and the counts come back: close to half `00` and half `11`, with a few stray outcomes from the simulated device's noise.
3. Try the others. "GHZ State" gives `000` and `111`. "Bernstein-Vazirani: Find 1011" returns `1011` on most shots. "Grover Search: Find 10" returns `10` on most shots.
4. "Refused Example: A For Loop" shows what happens to a circuit the service does not accept: the job fails with a clear reason.

"Choose file" loads a circuit from disk. The same five circuits are in `demo/circuits/` as `.qasm` files, and any OpenQASM 2 or 3 file works the same way.

**Documentation** is what a client's developer would read: how to submit a circuit over HTTP, with curl and Python examples, the limits and the error codes.

**Roadmap** shows the four stages: Alpha, Beta, Prod and Future Enhancements, with their dates.

## What it runs on

Jobs run on `fake_torino`, a simulation of a real IBM device including its noise, on your own machine. The "IBM hardware" option on the page is switched off until the service is given IBM access.

## If something goes wrong

- The header shows "Offline": the service has stopped. Run `make demo` again.
- The fonts look plain: the brand fonts did not download. The page works the same; run `make fonts` with a connection to fetch them.
- A job stays "queued" or "running" for more than a minute: stop the service with Ctrl-C and start it again.
