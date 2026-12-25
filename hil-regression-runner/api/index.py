"""Vercel serverless entry point.

Vercel serves public/ from its CDN and routes /api/* to this function
(see vercel.json). The FastAPI app itself is identical to the one that
runs locally and in Docker.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hil_runner.api import app  # noqa: F401
