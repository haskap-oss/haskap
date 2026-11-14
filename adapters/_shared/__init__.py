# adapters/_shared/__init__.py
# Purpose: What many adapters use. The supervisor half (model_env, outputs) runs in
#   Haskap's own Python; injail/ holds standard-library-only code an entry's shim may
#   import from inside its jail, under the entry's own interpreter.
