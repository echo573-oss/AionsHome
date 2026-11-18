"""书房: per-person annotation views over the shared coread library.

The books and comments live only in coread (NAS). This package reads and
writes them through coread's owner API / MCP and keeps just a little local
metadata (shelves, AI authorship, read marks) in data/study.db.
"""
