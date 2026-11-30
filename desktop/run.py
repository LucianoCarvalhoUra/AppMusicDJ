"""Ponto de entrada (usado pelo PyInstaller e para rodar em modo desenvolvimento: python run.py)."""
import multiprocessing
import sys

from djcrate.launcher import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
