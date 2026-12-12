"""Importing this package imports every module in it, so any file you drop
in this folder that uses @fetcher(...) registers itself automatically."""
import importlib
import pkgutil

for _mod in pkgutil.iter_modules(__path__):
    importlib.import_module(f"{__name__}.{_mod.name}")
