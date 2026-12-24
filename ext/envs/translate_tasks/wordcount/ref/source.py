#!/usr/bin/env python3
"""Reference implementation: print the number of whitespace-separated words on stdin."""
import sys

print(len(sys.stdin.read().split()))
