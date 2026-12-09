#!/bin/sh
set -eu
# SAFETY: do not run the original Rust transaction-search executable.
# This entry point runs only the offline Python estimator and its tests.
cd "$(dirname "$0")/.."
cd simulation
python3 -m unittest discover -s tests -v
python3 solana_arb_sim.py
