#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility entry point for the modular game_pilot package (CLI + MCP)."""

from game_pilot.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
