# adapters/lean_adapter/__init__.py
# Purpose: The adapter for QuantConnect LEAN (upstream/lean, Apache-2.0), an algorithmic trading
#   engine run for backtests only: its manifest, its runner (runner.py), the program that
#   runs a backtest inside its jail (shim/haskap_lean_backtest.py) and how its pinned build
#   was chosen (pin/).
# Used by: nothing imports it: harness.entries.run loads runner.py from its file.
